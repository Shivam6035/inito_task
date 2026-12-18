"""Tests for app-agnostic grouping accuracy, refactor bridging, and zero hardcoding."""

from __future__ import annotations

from pathlib import Path

from inito_task.evaluation import run_ablation
from inito_task.grouper import IssueSignature, OnlineGrouper
from inito_task.normalizer import detect_app_prefixes, normalize_trace

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = REPO_ROOT / "crash-report-categoriser" / "data"


def _register_new(grouper: OnlineGrouper, iid: str, trace, crashed: bool) -> None:
    grouper.register_signature(
        IssueSignature(
            issue_id=iid,
            primary_exception=trace.primary_exception,
            normalized_message=trace.normalized_message,
            in_app_frames=trace.in_app_frames,
            in_app_packages=trace.in_app_packages,
            system_frames=trace.system_frames,
            crashed=crashed,
            fingerprints={trace.exact_fingerprint},
        )
    )


def test_zero_hardcoded_app_names_in_src() -> None:
    """Production code must never hardcode the sample dataset's app/package name."""
    src_dir = REPO_ROOT / "src" / "inito_task"
    offenders = [
        str(p.relative_to(REPO_ROOT))
        for p in src_dir.rglob("*.py")
        if "driftwood" in p.read_text(encoding="utf-8").lower()
    ]
    assert offenders == [], f"Found hardcoded sample app references in: {offenders}"


def test_labelled_sample_ablation_beats_baseline_with_zero_overgrouping() -> None:
    labelled = DATA_DIR / "labelled-sample.txt"
    if not labelled.exists():
        return
    metrics_list, diagnostics = run_ablation(labelled)
    baseline, tier1, full = metrics_list

    assert baseline.bcubed_f1 < tier1.bcubed_f1 < full.bcubed_f1
    assert full.over_grouped_clusters == 0, f"Over-grouped: {diagnostics['over_grouped']}"
    assert full.bcubed_precision == 1.0
    assert full.bcubed_f1 >= 0.98
    assert full.v_measure >= 0.98
    assert full.adjusted_rand_index >= 0.98


def test_synthetic_other_app_generalization_and_refactors() -> None:
    """Verify dynamic package detection, wrapper separation, and code-move bridging on an unseen app."""
    t_cart_v1 = """java.lang.IllegalStateException: Order 11111111-2222-3333-4444-555555555555 already finalized
\tat org.acme.commerce.checkout.CartStore.saveOrder(CartStore.kt:41)
\tat org.acme.commerce.checkout.CheckoutViewModel$onSubmit$1.invokeSuspend(CheckoutViewModel.kt:88)
\tat kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:102)
"""
    # Release 2.0: class + method renamed AND coroutine lambda renumbered ($1 -> $2)
    t_cart_v2 = """java.lang.IllegalStateException: Order aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee already finalized
\tat org.acme.commerce.checkout.BasketRepository.persistOrder(BasketRepository.kt:64)
\tat org.acme.commerce.checkout.CheckoutViewModel$onSubmit$2.invokeSuspend(CheckoutViewModel.kt:95)
\tat kotlinx.coroutines.DispatchedTask.run(DispatchedTask.kt:120)
"""
    # Release 1.0 vs 2.0 helper extraction inserted on top of stack
    t_price_v1 = """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String org.acme.commerce.model.Coupon.getCode()' on a null object reference
\tat org.acme.commerce.cart.CartAdapter.bindItem(CartAdapter.kt:71)
\tat org.acme.commerce.cart.CartAdapter.onBindViewHolder(CartAdapter.kt:40)
"""
    t_price_v2 = """java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String org.acme.commerce.model.Coupon.getCode()' on a null object reference
\tat org.acme.commerce.cart.CartAdapter.bindCouponBadge(CartAdapter.kt:99)
\tat org.acme.commerce.cart.CartAdapter.bindItem(CartAdapter.kt:74)
\tat org.acme.commerce.cart.CartAdapter.onBindViewHolder(CartAdapter.kt:44)
"""
    # Two DISTINCT bugs sharing an identical BaseScreen wrapper (must NOT over-group)
    t_base_profile = """kotlin.UninitializedPropertyAccessException: lateinit property viewState has not been initialized
\tat org.acme.commerce.ui.BaseScreen.getViewState(BaseScreen.kt:19)
\tat org.acme.commerce.account.AccountScreen.onDestroyView(AccountScreen.kt:101)
"""
    t_base_search = """kotlin.UninitializedPropertyAccessException: lateinit property viewState has not been initialized
\tat org.acme.commerce.ui.BaseScreen.getViewState(BaseScreen.kt:19)
\tat org.acme.commerce.search.CatalogSearchScreen.onResume(CatalogSearchScreen.kt:55)
"""
    # Two DISTINCT HTTP errors sharing HttpClient wrapper (must NOT over-group)
    t_http_500 = """org.acme.commerce.net.HttpError: HTTP 500 for GET https://api.acme.test/v1/orders?cursor=abc123
{"error":"internal","request_id":"11111111-2222-3333-4444-555555555555"}
\tat org.acme.commerce.net.HttpError$Companion.from(HttpError.kt:15)
\tat org.acme.commerce.net.HttpClient.execute(HttpClient.kt:48)
\tat org.acme.commerce.orders.OrderApi.listOrders(OrderApi.kt:30)
"""
    t_http_401 = """org.acme.commerce.net.HttpError: HTTP 401 for GET https://api.acme.test/v1/profile
\tat org.acme.commerce.net.HttpError$Companion.from(HttpError.kt:15)
\tat org.acme.commerce.net.HttpClient.execute(HttpClient.kt:48)
\tat org.acme.commerce.account.AccountApi.getProfile(AccountApi.kt:22)
"""
    # Framework-only crash with zero in-app frames
    t_sys_1 = """java.lang.RuntimeException: android.os.TransactionTooLargeException: data parcel size 1500000 bytes
\tat android.app.servertransaction.PendingTransactionActions$StopInfo.run(PendingTransactionActions.java:166)
\tat android.os.Looper.loop(Looper.java:289)
Caused by: android.os.TransactionTooLargeException: data parcel size 1500000 bytes
\tat android.os.BinderProxy.transactNative(Native Method)
\tat android.os.BinderProxy.transact(BinderProxy.java:588)
"""
    t_sys_2 = """java.lang.RuntimeException: android.os.TransactionTooLargeException: data parcel size 2200000 bytes
\tat android.app.servertransaction.PendingTransactionActions$StopInfo.run(PendingTransactionActions.java:172)
\tat android.os.Looper.loop(Looper.java:279)
Caused by: android.os.TransactionTooLargeException: data parcel size 2200000 bytes
\tat android.os.BinderProxy.transactNative(Native Method)
\tat android.os.BinderProxy.transact(BinderProxy.java:595)
"""

    all_traces = [
        t_cart_v1, t_cart_v2, t_price_v1, t_price_v2,
        t_base_profile, t_base_search, t_http_500, t_http_401, t_sys_1, t_sys_2,
    ]
    prefixes = detect_app_prefixes(all_traces)
    assert "org.acme." in prefixes

    grouper = OnlineGrouper()

    # Rename bridging: CartStore.saveOrder -> BasketRepository.persistOrder
    nt_cart_v1 = normalize_trace(t_cart_v1, prefixes)
    _register_new(grouper, "ISS-0001", nt_cart_v1, crashed=False)
    nt_cart_v2 = normalize_trace(t_cart_v2, prefixes)
    matched_id, reason = grouper.match(nt_cart_v2, crashed=False)
    assert matched_id == "ISS-0001"
    assert reason == "tier2_rename_caller_msg_anchor"

    # Subsequent reports from the renamed release hit Tier-1 O(1) learned alias
    matched_again, reason_again = grouper.match(nt_cart_v2, crashed=False)
    assert matched_again == "ISS-0001"
    assert reason_again == "tier1_exact"

    # Helper extraction bridging: CartAdapter.bindCouponBadge -> bindItem
    nt_price_v1 = normalize_trace(t_price_v1, prefixes)
    _register_new(grouper, "ISS-0002", nt_price_v1, crashed=True)
    nt_price_v2 = normalize_trace(t_price_v2, prefixes)
    matched_p, reason_p = grouper.match(nt_price_v2, crashed=True)
    assert matched_p == "ISS-0002"
    assert reason_p == "tier2_helper_extraction"

    # BaseScreen distinct callers remain separate
    nt_prof = normalize_trace(t_base_profile, prefixes)
    _register_new(grouper, "ISS-0003", nt_prof, crashed=True)
    nt_search = normalize_trace(t_base_search, prefixes)
    assert grouper.match(nt_search, crashed=True)[0] is None

    # HTTP 500 vs HTTP 401 remain separate
    nt_500 = normalize_trace(t_http_500, prefixes)
    _register_new(grouper, "ISS-0004", nt_500, crashed=False)
    nt_401 = normalize_trace(t_http_401, prefixes)
    assert grouper.match(nt_401, crashed=False)[0] is None

    # Zero-in-app-frame system crash groups cleanly despite parcel size change
    nt_sys_1 = normalize_trace(t_sys_1, prefixes)
    _register_new(grouper, "ISS-0005", nt_sys_1, crashed=True)
    nt_sys_2 = normalize_trace(t_sys_2, prefixes)
    assert grouper.match(nt_sys_2, crashed=True)[0] == "ISS-0005"


def test_stackoverflow_recursion_collapse_and_truncation() -> None:
    repeated = "\n".join(
        "\tat org.acme.tree.NodeWalker.visit(NodeWalker.kt:30)\n"
        "\tat org.acme.tree.NodeWalker.flatten(NodeWalker.kt:18)"
        for _ in range(40)
    )
    t_truncated = f"java.lang.StackOverflowError: stack size 8192KB\n{repeated}"
    t_with_caller = (
        f"java.lang.StackOverflowError: stack size 8192KB\n{repeated}\n"
        "\tat org.acme.tree.TreeViewModel.load(TreeViewModel.kt:50)"
    )
    prefixes = {"org.acme."}
    nt1 = normalize_trace(t_truncated, prefixes)
    nt2 = normalize_trace(t_with_caller, prefixes)

    assert len(nt1.in_app_frames) == 2
    grouper = OnlineGrouper()
    _register_new(grouper, "ISS-0001", nt1, crashed=True)
    assert grouper.match(nt2, crashed=True)[0] == "ISS-0001"