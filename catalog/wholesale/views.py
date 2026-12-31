"""The buyer's pages: the runs, one run as shortlist, needs review and excluded, and the three actions a person takes.

Every page needs a signed in user: the numbers are a business's costs. Every change is a POST with a CSRF token.
"""
from urllib.parse import urlencode

from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, F, Q
from django.http import HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import path, reverse
from django.views.decorators.http import require_POST

from ..models import StockAlert, WholesaleLine, WholesaleRun
from . import alerts, approval

PAGE_SIZE = 50
OVERVIEW_ROWS = 5
TABS = (("shortlist", "Shortlist"), ("review", "Needs review"), ("excluded", "Excluded"))


@login_required
def runs(request):
    rows = WholesaleRun.objects.annotate(
        shortlist=Count("lines", filter=Q(lines__status="shortlist")),
        review=Count("lines", filter=Q(lines__status="review")),
        excluded=Count("lines", filter=Q(lines__status="excluded")),
        approved=Count("lines", filter=Q(lines__approved_at__isnull=False)),
    )[:50]
    return render(request, "wholesale/runs.html", {"runs": rows})


def _ordered(run: WholesaleRun, status: str):
    lines = run.lines.filter(status=status).select_related("approved_by")
    if status == "shortlist":
        return lines.order_by(F("profit_cents").desc(nulls_last=True), "line_no")
    if status == "review":  # a yes on a row whose numbers already pass is worth money: those first, advised ones on top
        return lines.order_by("held_reasons", "-model_verdict", "line_no")
    return lines.order_by("line_no")


@login_required
def run_detail(request, pk: int):
    run = get_object_or_404(WholesaleRun, pk=pk)
    tab = request.GET.get("tab", "overview")
    if tab not in dict(TABS):
        tab = "overview"
    counts = dict(run.lines.values_list("status").annotate(n=Count("id")).order_by())
    context = {
        "run": run, "tab": tab, "tabs": [(key, label, counts.get(key, 0)) for key, label in TABS],
        "approved": run.lines.filter(approved_at__isnull=False).count(),
    }
    if tab == "overview":
        context["sample"] = {key: _ordered(run, key)[:OVERVIEW_ROWS] for key, _ in TABS}
    else:
        context["page"] = Paginator(_ordered(run, tab), PAGE_SIZE).get_page(request.GET.get("page"))
    return render(request, "wholesale/run.html", context)


def _back(line: WholesaleLine, request):
    query = "?" + urlencode({"tab": request.POST.get("tab", "shortlist"), "page": request.POST.get("page", "1")})
    return redirect(reverse("wholesale-run", args=[line.run_id]) + query)


def _act(request, line_id: int, action):
    get_object_or_404(WholesaleLine, pk=line_id)
    try:
        line = action()
    except approval.NotAllowed as exc:
        return HttpResponse(f"{exc}. Go back and reload the page.", status=409, content_type="text/plain; charset=utf-8")
    return _back(line, request)


@require_POST
@login_required
def decide(request, line_id: int):
    answer = request.POST.get("same")
    if answer not in ("yes", "no"):
        return HttpResponseBadRequest("answer yes or no")
    return _act(request, line_id, lambda: approval.decide(line_id, request.user, answer == "yes"))


@require_POST
@login_required
def approve(request, line_id: int):
    return _act(request, line_id, lambda: approval.approve(line_id, request.user))


@require_POST
@login_required
def withdraw(request, line_id: int):
    return _act(request, line_id, lambda: approval.withdraw(line_id))


@login_required
def purchase_list(request, pk: int):
    run = get_object_or_404(WholesaleRun, pk=pk)
    response = HttpResponse(approval.purchase_list(run), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="purchase-list-run-{run.pk}.csv"'
    return response


ALERT_STATES = {
    "open": ("Open", Q(handled_at__isnull=True, cleared_at__isnull=True)),
    "handled": ("Handled", Q(handled_at__isnull=False, cleared_at__isnull=True)),
    "cleared": ("Cleared", Q(cleared_at__isnull=False)),
}


@login_required
def stock_alerts(request):
    state = request.GET.get("show", "open")
    if state not in ALERT_STATES:
        state = "open"
    rows = StockAlert.objects.filter(ALERT_STATES[state][1]).select_related("handled_by").order_by("kind", "-units", "sku", "pk")
    latest = StockAlert.objects.order_by("-last_seen").first()
    return render(request, "wholesale/alerts.html", {
        "state": state, "page": Paginator(rows, PAGE_SIZE).get_page(request.GET.get("page")),
        "states": [(key, label, StockAlert.objects.filter(where).count()) for key, (label, where) in ALERT_STATES.items()],
        "accounts": sorted(StockAlert.objects.values_list("account", flat=True).distinct()),
        "last_read": latest.last_seen if latest else None,
    })


def _alert_action(request, alert_id: int, action):
    get_object_or_404(StockAlert, pk=alert_id)
    try:
        action()
    except alerts.NotAllowed as exc:
        return HttpResponse(f"{exc}. Go back and reload the page.", status=409, content_type="text/plain; charset=utf-8")
    query = urlencode({"show": request.POST.get("show", "open"), "page": request.POST.get("page", "1")})
    return redirect(reverse("wholesale-alerts") + "?" + query)


@require_POST
@login_required
def alert_handle(request, alert_id: int):
    units = request.POST.get("units", "")
    if not units.isdigit():
        return HttpResponseBadRequest("say how many units the page showed")
    return _alert_action(request, alert_id, lambda: alerts.handle(alert_id, request.user, int(units)))


@require_POST
@login_required
def alert_reopen(request, alert_id: int):
    return _alert_action(request, alert_id, lambda: alerts.reopen(alert_id))


urlpatterns = [
    path("alerts/", stock_alerts, name="wholesale-alerts"),
    path("alerts/<int:alert_id>/handle/", alert_handle, name="wholesale-alert-handle"),
    path("alerts/<int:alert_id>/reopen/", alert_reopen, name="wholesale-alert-reopen"),
    path("", runs, name="wholesale-runs"),
    path("<int:pk>/", run_detail, name="wholesale-run"),
    path("<int:pk>/purchase-list.csv", purchase_list, name="wholesale-purchase-list"),
    path("line/<int:line_id>/decide/", decide, name="wholesale-decide"),
    path("line/<int:line_id>/approve/", approve, name="wholesale-approve"),
    path("line/<int:line_id>/withdraw/", withdraw, name="wholesale-withdraw"),
    path("login/", auth_views.LoginView.as_view(template_name="wholesale/login.html"), name="login"),
    path("logout/", auth_views.LogoutView.as_view(), name="logout"),
]
