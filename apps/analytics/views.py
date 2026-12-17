import json
from urllib.parse import urlencode, urlsplit

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_not_required, login_required
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, F, Prefetch, Q
from django.http import Http404, HttpResponse, JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_POST

from apps.core.models import AnalystProfile, Platform
from apps.core.permissions import (
    require_page, require_role_at_least, require_writer_role, user_can_access,
)
from apps.core.selectors import get_active_project, scope_to_tenant
from apps.governance import regulatory
from apps.governance.neutrality import NEUTRALITY_NOTICE, require_political_monitoring
from apps.governance.services import record_audit_entry
from . import (
    attribution, briefs, drivers, escalation, exports, incidents, media_report_pdf,
    selectors, services, taxonomy,
)
from .exceptions import PermissionDeniedError, TanggapError
from .metrics import EvidenceRef, incident_pk, resolve_evidence
from .models import (
    ActorSentimentAssessment, AttributionTarget, BrowserPushSubscription, DailyBrief,
    DailyBriefIssue, Issue, IssueMergeHistory, LabelCorrection, Mention,
    MentionRawPayload, PoliticalIssue, ResponseAction,
)


def _export_max_rows():
    """Resolve the configurable export cap (FR-20.3) from Runtime Settings, with
    a safe default. Imported lazily to avoid an app-level import cycle."""
    try:
        from apps.governance.runtime import get_setting

        value = get_setting("export.max_rows")
        return int(value) if value else exports.MAX_ROWS_DEFAULT
    except (ImportError, ValueError, TypeError):
        return exports.MAX_ROWS_DEFAULT


def _filtered_mentions(queryset, params):
    """Apply one filter contract to both the feed and data exports."""
    filters = {
        "platform": (params.get("platform") or "").strip(),
        "sentiment": (params.get("sentiment") or "").strip(),
        "author": (params.get("author") or "").strip(),
        "query": (params.get("q") or "").strip(),
        "content_type": (params.get("content_type") or "").strip(),
        "date_from": (params.get("from") or "").strip(),
        "date_to": (params.get("to") or "").strip(),
    }

    if filters["platform"]:
        queryset = queryset.filter(platform__slug=filters["platform"])
    valid_sentiments = {key for key, _label in Mention.SENTIMENT_CHOICES}
    if filters["sentiment"] in valid_sentiments:
        queryset = queryset.filter(sentiment=filters["sentiment"])
    elif filters["sentiment"]:
        filters["sentiment"] = ""
    if filters["author"]:
        queryset = queryset.filter(author_handle__icontains=filters["author"])
    if filters["query"]:
        queryset = queryset.filter(
            Q(content_snippet__icontains=filters["query"])
            | Q(matched_keyword__icontains=filters["query"])
        )
    valid_content_types = {key for key, _label in Mention.CONTENT_CHOICES}
    if filters["content_type"] in valid_content_types:
        queryset = queryset.filter(content_type=filters["content_type"])
    elif filters["content_type"]:
        filters["content_type"] = ""

    date_from = parse_date(filters["date_from"])
    date_to = parse_date(filters["date_to"])
    if filters["date_from"] and date_from is None:
        filters["date_from"] = ""
    if filters["date_to"] and date_to is None:
        filters["date_to"] = ""
    if date_from and date_to and date_from > date_to:
        date_from, date_to = date_to, date_from
        filters["date_from"] = date_from.isoformat()
        filters["date_to"] = date_to.isoformat()
    if date_from:
        queryset = queryset.filter(posted_at__date__gte=date_from)
    if date_to:
        queryset = queryset.filter(posted_at__date__lte=date_to)

    return queryset, filters


def _filter_query_string(filters, evidence_ref=None):
    query = {
        "platform": filters["platform"],
        "sentiment": filters["sentiment"],
        "author": filters["author"],
        "q": filters["query"],
        "content_type": filters["content_type"],
        "from": filters["date_from"],
        "to": filters["date_to"],
    }
    return urlencode(_evidence_query_params(evidence_ref) | {
        key: value for key, value in query.items() if value
    })


def _evidence_query_params(ref):
    if ref is None:
        return {}
    params = {"bukti": ref.kind, **ref.params}
    if ref.kind == "attribution" and "attribution_sentiment" not in params:
        legacy_sentiment = params.pop("sentiment", None)
        if legacy_sentiment:
            params["attribution_sentiment"] = legacy_sentiment
    return params


def _apply_evidence(queryset, request):
    """Resolve incident links in the incident's project, never a foreign tenant."""
    params = request.GET
    ref = EvidenceRef.from_params(params)
    if ref is not None and "incident" in ref.params:
        from .models import Incident

        project_id = (
            scope_to_tenant(Incident.objects.all(), request)
            .filter(pk=incident_pk(ref.params["incident"]))
            .values_list("project_id", flat=True)
            .first()
        )
    else:
        project = get_active_project(request)
        project_id = project.pk if project else None

    if ref is None:
        return queryset, params, ref, project_id
    if (
        ref.kind == "attribution" and "sentiment" in ref.params
        and "attribution_sentiment" not in ref.params
    ):
        params = params.copy()
        params.pop("sentiment", None)

    if project_id is None:
        return queryset.none(), params, ref, project_id
    evidence_ids = resolve_evidence(project_id, ref).values("pk")
    return queryset.filter(pk__in=evidence_ids), params, ref, project_id


@require_page("export")
def export_mentions(request):
    fmt = request.GET.get("format", "csv").lower()
    queryset = scope_to_tenant(
        Mention.objects.select_related("platform"), request
    )
    queryset, params, evidence_ref, _project_id = _apply_evidence(queryset, request)
    queryset, filters = _filtered_mentions(queryset, params)
    rows = exports.iter_export_rows(queryset, max_rows=_export_max_rows())
    stamp = timezone.now().strftime("%Y%m%d-%H%M")
    record_audit_entry(
        actor_label=request.user.get_full_name() or request.user.username,
        action=f"Mengekspor sebutan {fmt.upper()}",
        target=_filter_query_string(filters, evidence_ref) or "tanpa filter",
    )

    if fmt == "xlsx":
        content = exports.rows_to_xlsx(rows)
        response = HttpResponse(
            content,
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        response["Content-Disposition"] = f'attachment; filename="mentions-{stamp}.xlsx"'
        return response

    response = StreamingHttpResponse(exports.rows_to_csv(rows), content_type="text/csv; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="mentions-{stamp}.csv"'
    return response


@require_page("feed")
def feed(request):
    """Raw mention feed, filterable by platform/sentiment/author/date (FR-3.1),
    tenant-scoped (FR-1.2).

    Also the landing point for every KPI drill-down: a `?bukti=` reference from
    any metric on any screen resolves here, through the one shared resolver, so a
    number can never link to evidence its own definition does not reproduce.
    """
    mentions = scope_to_tenant(
        # `province`/`regency` are joined because the evidence panel renders the
        # location row when it exists. Without the join, a page of 25 located mentions
        # costs up to 50 extra queries — one for the regency, one for its province —
        # for two short strings each.
        Mention.objects.select_related(
            "platform", "author", "parent", "province", "regency"
        )
        .prefetch_related(
            # The payload row is needed for the evidence panel, but the `payload` column
            # is not: a portal article is ~100 KB and the feed renders 25 rows.
            # `select_related("raw_payload")` would pull all of it on every page view;
            # `Prefetch` with `.only()` keeps the join and drops the column.
            #
            # `mention_id` must stay in `.only()` so the prefetch can attach each row to
            # its parent. The panel renders `byte_size` and `captured_at`; selecting them
            # here is what keeps it from issuing one extra query per mention.
            Prefetch(
                "raw_payload",
                queryset=MentionRawPayload.objects.only(
                    "mention_id", "checksum", "byte_size", "captured_at"
                ),
            ),
            "actor_sentiments__actor", "attributions__target", "drivers__driver"
        ),
        request,
    ).order_by("-posted_at")

    mentions, params, evidence_ref, project_id = _apply_evidence(mentions, request)
    mentions, filters = _filtered_mentions(mentions, params)

    paginator = Paginator(mentions, 25)
    page = paginator.get_page(request.GET.get("page"))
    filter_query = _filter_query_string(filters, evidence_ref)
    return render(request, "analytics/feed.html", {
        "active_nav": "feed",
        "page_obj": page,
        "platforms": Platform.objects.order_by("display_name"),
        "sentiment_choices": Mention.SENTIMENT_CHOICES,
        "content_type_choices": Mention.CONTENT_CHOICES,
        "filters": filters,
        "filter_query": filter_query,
        "export_query": f"{filter_query}&" if filter_query else "",
        "evidence_ref": evidence_ref,
        "evidence_params": _evidence_query_params(evidence_ref),
        "attribution_targets": (
            AttributionTarget.objects.filter(project_id=project_id, is_active=True)
            .order_by("name") if project_id else []
        ),
    })


@require_page("feed")
@require_writer_role
@require_POST
def correct_attribution(request, mention_id):
    """Correct who a mention's criticism is aimed at.

    Attribution is the number a government reader is most likely to challenge, so
    the correction path is first-class: the fix is recorded as tuning feedback and
    is protected from being reverted by the next automatic re-run.
    """
    mention = get_object_or_404(
        scope_to_tenant(Mention.objects.all(), request), pk=mention_id
    )
    target = get_object_or_404(
        AttributionTarget.objects.filter(project=mention.project),
        pk=request.POST.get("target") or 0,
    )
    by = request.user.get_full_name() or request.user.username

    if request.POST.get("action") == "hapus":
        attribution.remove(mention, target, by)
        messages.success(request, "Atribusi dihapus dan dicatat sebagai koreksi manual.")
        return redirect(_feed_redirect(request))

    sentiment = request.POST.get("sentiment", "")
    if sentiment not in {key for key, _label in Mention.SENTIMENT_CHOICES}:
        messages.error(request, "Nilai sentimen tidak valid.")
        return redirect(_feed_redirect(request))

    attribution.correct(mention, target, sentiment, by)
    messages.success(request, "Atribusi diperbarui dan dicatat sebagai koreksi manual.")
    return redirect(_feed_redirect(request))


def _feed_redirect(request):
    """Return to the feed keeping the filters the correction was made under."""
    query = request.POST.get("next_query", "")
    base = reverse("analytics:feed")
    return f"{base}?{query}" if query else base


@require_page("feed")
@require_writer_role
@require_POST
def correct_sentiment(request, mention_id):
    """Manually override a mention's sentiment (FR-5.3), recording the change as
    correction history / model-tuning feedback (FR-19.2)."""
    mention = get_object_or_404(
        scope_to_tenant(Mention.objects.all(), request), pk=mention_id
    )
    new_value = request.POST.get("sentiment", "")
    valid = {key for key, _label in Mention.SENTIMENT_CHOICES}
    if new_value not in valid:
        messages.error(request, "Nilai sentimen tidak valid.")
        return redirect("analytics:feed")

    if new_value != mention.sentiment:
        LabelCorrection.objects.create(
            mention=mention, field="sentiment", old_value=mention.sentiment,
            new_value=new_value, corrected_by=request.user.get_full_name() or request.user.username,
        )
        mention.sentiment = new_value
        mention.sentiment_model = "manual"
        mention.save(update_fields=["sentiment", "sentiment_model"])
        messages.success(request, "Sentimen diperbarui dan dicatat sebagai koreksi manual.")
    return redirect("analytics:feed")


@require_page("feed")
@require_writer_role
@require_POST
def correct_actor_sentiment(request, mention_id, assessment_id):
    mention = get_object_or_404(
        scope_to_tenant(Mention.objects.all(), request), pk=mention_id
    )
    assessment = get_object_or_404(
        ActorSentimentAssessment.objects.select_related("actor"),
        pk=assessment_id,
        mention=mention,
    )
    new_value = request.POST.get("sentiment", "")
    valid = {key for key, _label in Mention.SENTIMENT_CHOICES}
    if new_value not in valid:
        messages.error(request, "Nilai sentimen aktor tidak valid.")
        return redirect("analytics:feed")
    if new_value != assessment.sentiment:
        assessment.sentiment = new_value
        assessment.source = ActorSentimentAssessment.SOURCE_MANUAL
        assessment.reviewed_by = request.user.get_full_name() or request.user.username
        assessment.save(update_fields=["sentiment", "source", "reviewed_by", "updated_at"])
        record_audit_entry(
            actor_label=assessment.reviewed_by,
            action="Mengoreksi sentimen per aktor",
            target=f"{assessment.actor.name} / mention {mention.id}: {new_value}",
        )
        messages.success(
            request, f"Sentimen terhadap {assessment.actor.name} diperbarui."
        )
    return redirect("analytics:feed")


@require_page("ringkasan")
def ringkasan(request):
    project = get_active_project(request)
    summary = selectors.ringkasan_summary(project) if project else None
    alerts = selectors.recent_alerts(project) if project else []
    return render(request, "analytics/ringkasan.html", {
        "active_nav": "ringkasan",
        "summary": summary,
        "alerts": alerts,
        "attribution": selectors.attribution_summary(project) if project else None,
        "drivers": selectors.driver_summary(project) if project else None,
        "threads": selectors.thread_summary(project) if project else None,
        "can_export": user_can_access(request.user, "export"),
    })


@require_page("war_room")
def war_room(request):
    project = get_active_project(request)
    issue = (
        PoliticalIssue.objects.filter(
            project=project, status=PoliticalIssue.STATUS_ACTIVE
        ).first()
        if project else None
    )
    summary = selectors.war_room_summary(issue) if issue else None
    return render(request, "analytics/war_room.html", {
        "active_nav": "war_room",
        "summary": summary,
        "issue": issue,
        "response_actions": (
            ResponseAction.objects.filter(issue=issue)[:10] if issue else []
        ),
        "action_choices": ResponseAction.ACTION_CHOICES,
    })


@require_page("narasi")
@require_political_monitoring("Narasi & perbandingan kubu")
def narasi(request):
    project = get_active_project(request)
    issue = (
        PoliticalIssue.objects.filter(
            project=project, status=PoliticalIssue.STATUS_ACTIVE
        ).first()
        if project else None
    )
    summary = selectors.narasi_summary(issue) if issue else None
    return render(request, "analytics/narasi.html", {
        "active_nav": "narasi",
        "summary": summary,
        "neutrality_notice": NEUTRALITY_NOTICE,
    })


@require_page("sosiograf")
def sosiograf(request):
    """Interaction sociograph: influential accounts as a server-rendered graph,
    with coordination-flagged accounts highlighted."""
    project = get_active_project(request)
    summary = selectors.sosiograf_summary(project) if project else None
    return render(request, "analytics/sosiograf.html", {
        "active_nav": "sosiograf",
        "summary": summary,
    })


@require_page("laporan")
def laporan(request):
    """Report center: archive of finalized daily briefs plus a periodic recap of
    the reporting window, with links to the raw-data exports."""
    project = get_active_project(request)
    start_date, end_date, days = _laporan_period(request)
    summary = (
        selectors.laporan_summary(
            project, days=days, start_date=start_date, end_date=end_date
        )
        if project else None
    )
    return render(request, "analytics/laporan.html", {
        "active_nav": "laporan",
        "summary": summary,
        "can_export": user_can_access(request.user, "export"),
    })


def _laporan_period(request):
    try:
        days = min(max(int(request.GET.get("periode", 30)), 1), 366)
    except (TypeError, ValueError):
        days = 30
    end_date = parse_date(request.GET.get("to") or "") or timezone.localdate()
    start_date = parse_date(request.GET.get("from") or "")
    if start_date is None:
        start_date = end_date - timezone.timedelta(days=days - 1)
    if start_date > end_date:
        start_date, end_date = end_date, start_date
    if (end_date - start_date).days >= 366:
        start_date = end_date - timezone.timedelta(days=365)
    return start_date, end_date, (end_date - start_date).days + 1


@require_page("laporan")
def laporan_pdf(request):
    """Generate the reviewed date range as a real PDF inside PANTAU."""
    project = get_active_project(request)
    if project is None:
        raise Http404("Proyek aktif tidak ditemukan.")
    start_date, end_date, days = _laporan_period(request)
    summary = selectors.laporan_summary(
        project, days=days, start_date=start_date, end_date=end_date
    )
    actor = request.user.get_full_name() or request.user.username
    content = media_report_pdf.build(
        summary,
        institution=project.tenant.name,
        project_name=project.name,
        generated_by=actor,
    )
    record_audit_entry(
        actor_label=actor,
        action="Menghasilkan PDF analisis media",
        target=f"{project.name}: {start_date} s.d. {end_date}",
    )
    filename = f"analisis-media-{start_date:%Y%m%d}-{end_date:%Y%m%d}.pdf"
    response = HttpResponse(content, content_type="application/pdf")
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    response["Content-Length"] = len(content)
    return response


@require_page("regional")
def regional(request):
    project = get_active_project(request)
    selected_province = request.GET.get("provinsi") or None
    summary = selectors.regional_summary(project, selected_province) if project else None
    return render(request, "analytics/regional.html", {"active_nav": "regional", "summary": summary})


@require_page("taxonomy")
def taxonomy_view(request):
    """Issue Taxonomy tool page (FR-3A): manual review queue for unlabeled content,
    plus issue merge/unmerge management."""
    project = get_active_project(request)
    queue = (
        taxonomy.review_queue(project).select_related("platform").order_by("-posted_at")[:25]
        if project else []
    )
    issues = Issue.objects.filter(is_active=True).select_related("subcategory__category")
    return render(request, "analytics/taxonomy.html", {
        "active_nav": "taxonomy",
        "queue": queue,
        "issues": issues,
        "merges": IssueMergeHistory.objects.filter(reversed_at__isnull=True)[:10],
    })


@require_page("taxonomy")
@require_POST
def assign_issue(request, mention_id):
    mention = get_object_or_404(scope_to_tenant(Mention.objects.all(), request), pk=mention_id)
    issue = get_object_or_404(Issue, pk=request.POST.get("issue"), is_active=True)
    taxonomy.assign_issue(
        mention, issue, by=request.user.get_full_name() or request.user.username
    )
    messages.success(request, f'Konten dilabeli ke isu "{issue.name}".')
    return redirect("analytics:taxonomy")


@require_page("taxonomy")
@require_POST
def merge_issues(request):
    source_ids = [int(v) for v in request.POST.getlist("source") if v]
    target_id = request.POST.get("target")
    if not source_ids or not target_id:
        messages.error(request, "Pilih minimal satu isu sumber dan satu isu tujuan.")
        return redirect("analytics:taxonomy")

    taxonomy.merge_issues(
        source_ids, int(target_id),
        performed_by=request.user.get_full_name() or request.user.username,
    )
    messages.success(request, "Isu digabungkan. Aksi ini dapat dibatalkan (unmerge).")
    return redirect("analytics:taxonomy")


@require_page("taxonomy")
@require_POST
def unmerge_issues(request, history_id):
    history = get_object_or_404(IssueMergeHistory, pk=history_id)
    taxonomy.unmerge(history)
    messages.success(request, "Penggabungan isu dibatalkan.")
    return redirect("analytics:taxonomy")


@require_page("war_room")
@require_writer_role
@require_POST
def log_response(request, issue_id):
    """Log a response action against the War Room timeline (FR-28.2), creating a
    single auditable record of the narrative event and the institution's response."""
    # Scoped to the caller's project, not looked up by bare id: without the project in the
    # lookup, any analyst could write into another tenant's War Room timeline by guessing
    # an integer (FR-1.2).
    project = get_active_project(request)
    issue = get_object_or_404(PoliticalIssue, pk=issue_id, project=project)
    description = (request.POST.get("description") or "").strip()
    action_type = request.POST.get("action_type", "")
    valid = {key for key, _label in ResponseAction.ACTION_CHOICES}

    if not description or action_type not in valid:
        messages.error(request, "Jenis aksi dan deskripsi wajib diisi.")
        return redirect("analytics:war_room")

    ResponseAction.objects.create(
        issue=issue,
        action_type=action_type,
        description=description,
        logged_by=request.user.get_full_name() or request.user.username,
        occurred_at=timezone.now(),
    )
    record_audit_entry(
        actor_label=request.user.get_full_name() or request.user.username,
        action="Mencatat aksi respons War Room",
        target=issue.title,
    )
    messages.success(request, "Aksi respons dicatat pada linimasa War Room.")
    return redirect("analytics:war_room")


@require_page("brief")
def brief_view(request):
    """Daily Executive Brief (FR-30): draft review workspace for the Analyst /
    Spokesperson — edit, approve, reorder, then finalize (which locks it)."""
    project = get_active_project(request)
    brief_date = request.GET.get("tanggal")
    if brief_date:
        parsed = parse_date(brief_date)
    else:
        parsed = timezone.localdate() - timezone.timedelta(days=1)

    brief = (
        DailyBrief.objects.filter(project=project, brief_date=parsed).first()
        if project else None
    )
    profile = getattr(request.user, "analyst_profile", None)
    can_reopen_brief = profile is not None and profile.role in (
        AnalystProfile.ROLE_TENANT_ADMIN, AnalystProfile.ROLE_SUPER_ADMIN,
    )
    return render(request, "analytics/brief.html", {
        "active_nav": "brief",
        "brief": brief,
        "brief_date": parsed,
        "risk_labels": regulatory.RISK_LABELS,
        "recent": DailyBrief.objects.filter(project=project)[:7] if project else [],
        "can_reopen_brief": can_reopen_brief,
    })


@require_page("brief")
def brief_print(request, brief_id):
    """Standalone print-ready rendering of a brief (save as PDF via the browser's
    print dialog). Drafts carry a watermark — only a final brief speaks for the
    institution (FR-30.2)."""
    project = get_active_project(request)
    brief = get_object_or_404(DailyBrief, pk=brief_id, project=project)
    record_audit_entry(
        actor_label=request.user.get_full_name() or request.user.username,
        action="Membuka brief versi cetak",
        target=str(brief.brief_date),
    )
    return render(request, "analytics/brief_print.html", {
        "brief": brief,
        "instansi": project.tenant.name,
        "proyek": project.name,
        "risk_labels": regulatory.RISK_LABELS,
    })


@require_page("brief")
@require_writer_role
@require_POST
def generate_brief(request):
    project = get_active_project(request)
    parsed = parse_date(request.POST.get("tanggal") or "") or (
        timezone.localdate() - timezone.timedelta(days=1)
    )
    actor = request.user.get_full_name() or request.user.username
    try:
        brief = briefs.generate(project, parsed, triggered_by=actor)
    except briefs.BriefAlreadyGenerating:
        messages.warning(request, "Pembuatan brief untuk tanggal ini sedang berjalan.")
        return redirect(f"{reverse('analytics:brief')}?tanggal={parsed}")
    except briefs.BriefLocked:
        messages.error(request, "Brief sudah final dan tidak dapat dibuat ulang.")
        return redirect(f"{reverse('analytics:brief')}?tanggal={parsed}")

    record_audit_entry(
        actor_label=actor, action="Membuat draf sorotan", target=str(parsed),
    )
    messages.success(
        request,
        f"Draf brief dibuat: {brief.issues.count()} isu. Semua konten AI wajib ditinjau manusia.",
    )
    return redirect(f"{reverse('analytics:brief')}?tanggal={parsed}")


@require_page("brief")
@require_writer_role
@require_POST
def review_brief_issue(request, issue_id):
    item = get_object_or_404(DailyBriefIssue, pk=issue_id)
    actor = request.user.get_full_name() or request.user.username
    action = request.POST.get("action")
    try:
        if action == "save":
            briefs.edit_issue(item, content=request.POST.get("content", ""), edited_by=actor)
            messages.success(request, "Suntingan disimpan.")
        elif action == "approve":
            briefs.approve_issue(item, approved_by=actor)
            messages.success(request, f'Isu "{item.title}" disetujui.')
    except briefs.BriefLocked as exc:
        messages.error(request, str(exc))
    return redirect(f"{reverse('analytics:brief')}?tanggal={item.brief.brief_date}")


@require_page("brief")
@require_writer_role
@require_POST
def finalize_brief(request, brief_id):
    brief = get_object_or_404(DailyBrief, pk=brief_id)
    actor = request.user.get_full_name() or request.user.username
    try:
        briefs.finalize(brief, finalized_by=actor)
    except briefs.BriefNotReviewed as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('analytics:brief')}?tanggal={brief.brief_date}")
    except briefs.BriefLocked as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('analytics:brief')}?tanggal={brief.brief_date}")

    record_audit_entry(
        actor_label=actor, action="Memfinalisasi sorotan", target=str(brief.brief_date),
    )
    messages.success(request, "Brief difinalisasi dan dikunci.")
    return redirect(f"{reverse('analytics:brief')}?tanggal={brief.brief_date}")


@require_page("brief")
@require_role_at_least(AnalystProfile.ROLE_TENANT_ADMIN, AnalystProfile.ROLE_SUPER_ADMIN)
@require_POST
def reopen_brief(request, brief_id):
    """Emergency correction path (ISS-BTX-001): return a finalized brief to Draft
    so a substantive error (e.g. a misquoted regulation) can be fixed without a
    direct database edit. Restricted to Tenant Admin / Super Admin and recorded
    in the audit log, same as finalize itself."""
    brief = get_object_or_404(DailyBrief, pk=brief_id)
    actor = request.user.get_full_name() or request.user.username
    try:
        briefs.reopen(brief, actor=actor)
    except briefs.BriefNotFinal as exc:
        messages.error(request, str(exc))
        return redirect(f"{reverse('analytics:brief')}?tanggal={brief.brief_date}")

    record_audit_entry(
        actor_label=actor, action="Membuka kembali sorotan untuk revisi", target=str(brief.brief_date),
    )
    messages.success(request, "Brief dibuka kembali sebagai draf.")
    return redirect(f"{reverse('analytics:brief')}?tanggal={brief.brief_date}")


def _actor(request):
    """The human to record against an action — never 'sistem' for a user action."""
    return request.user.get_full_name() or request.user.username


def _get_incident(request, incident_id):
    """Fetch a tenant-scoped incident or 404. Never trust the id alone (FR-1.2)."""
    from .models import Incident

    return get_object_or_404(
        scope_to_tenant(Incident.objects.all(), request), pk=incident_id
    )


def _active_alert_project(request):
    """Resolve user's active project (BUG-02 AnalystProfile.project with legacy fallback)."""
    profile = getattr(request.user, "analyst_profile", None)
    if profile is not None and profile.project_id:
        return profile.project
    return get_active_project(request)


def _get_alert(request, alert_id):
    """Fetch a project/tenant-scoped alert or 404. Never trust the id alone (FR-SEC-001, BUG-02)."""
    from .models import Alert

    project = _active_alert_project(request)
    if project is None:
        raise Http404("Peringatan tidak ditemukan.")
    return get_object_or_404(Alert.objects.filter(project=project), pk=alert_id)


@require_page("insiden")
@require_GET
def alert_list(request):
    """FR-UI-001, NFR-PERF-002: Daftar alert dengan filter status/pemilik/'milik saya'."""
    from .models import Alert

    User = get_user_model()
    project = _active_alert_project(request)

    if project is not None:
        base_qs = Alert.objects.filter(project=project).select_related(
            "assignee", "rule", "incident"
        )
    else:
        base_qs = Alert.objects.none()

    status_counts = base_qs.aggregate(
        new=Count("id", filter=Q(status=Alert.STATUS_NEW)),
        acknowledged=Count("id", filter=Q(status=Alert.STATUS_ACKNOWLEDGED)),
        assigned=Count("id", filter=Q(status=Alert.STATUS_ASSIGNED)),
        resolved=Count("id", filter=Q(status=Alert.STATUS_RESOLVED)),
        reopened=Count("id", filter=Q(status=Alert.STATUS_REOPENED)),
        total=Count("id"),
    )

    queryset = base_qs
    valid_statuses = {key for key, _label in Alert.STATUS_CHOICES}
    status_filter = (request.GET.get("status") or "").strip()
    if status_filter in valid_statuses:
        queryset = queryset.filter(status=status_filter)
    else:
        status_filter = ""

    assignee_filter = (request.GET.get("assignee") or "").strip()
    if assignee_filter == "me":
        queryset = queryset.filter(assignee=request.user)
    elif assignee_filter == "unassigned":
        queryset = queryset.filter(assignee__isnull=True)
    elif assignee_filter.isdigit():
        queryset = queryset.filter(assignee_id=int(assignee_filter))
    else:
        assignee_filter = ""

    queryset = queryset.order_by(F("status_changed_at").desc(nulls_last=True), "-triggered_at")
    paginator = Paginator(queryset, 25)
    alerts_page = paginator.get_page(request.GET.get("page", 1))

    analysts = (
        User.objects.filter(
            analyst_profile__tenant=project.tenant,
            analyst_profile__role__in=[
                AnalystProfile.ROLE_ANALYST,
                AnalystProfile.ROLE_TENANT_ADMIN,
            ],
            is_active=True,
        ).order_by("username")
        if project is not None
        else User.objects.none()
    )

    return render(request, "analytics/alert_list.html", {
        "active_nav": "peringatan",
        "alerts": alerts_page,
        "analysts": analysts,
        "status_filter": status_filter,
        "assignee_filter": assignee_filter,
        "status_counts": status_counts,
        "status_choices": Alert.STATUS_CHOICES,
    })


@require_page("insiden")
@require_role_at_least(AnalystProfile.ROLE_TENANT_ADMIN, AnalystProfile.ROLE_SUPER_ADMIN)
@require_GET
def workload_dashboard(request):
    """FR-DB-001..003: Dashboard beban kerja analis per status untuk koordinator."""
    project = _active_alert_project(request)
    data = selectors.get_workload_dashboard(project)

    return render(request, "analytics/workload_dashboard.html", {
        "active_nav": "peringatan",
        "by_analyst": data["by_analyst"],
        "unassigned": data["unassigned"],
        "status_totals": data["status_totals"],
    })


@require_page("insiden")
@require_GET
def alert_detail(request, alert_id):
    """FR-UI-002, FR-UI-003: Detail alert dengan riwayat transisi dan aksi kondisional."""
    from .models import Alert, Incident

    User = get_user_model()
    project = _active_alert_project(request)
    if project is None:
        raise Http404("Peringatan tidak ditemukan.")
    alert = get_object_or_404(
        Alert.objects.filter(project=project)
        .select_related("assignee", "project", "rule", "incident")
        .prefetch_related(
            "transitions__actor",
            "transitions__assignee_from",
            "transitions__assignee_to",
        ),
        pk=alert_id,
    )

    transitions = alert.transitions.all()
    try:
        incident = alert.incident
    except Incident.DoesNotExist:
        incident = None

    profile = getattr(request.user, "analyst_profile", None)
    role = profile.role if profile else None
    is_analyst = role == AnalystProfile.ROLE_ANALYST
    is_coordinator = role == AnalystProfile.ROLE_TENANT_ADMIN
    is_super_admin = role == AnalystProfile.ROLE_SUPER_ADMIN
    can_lifecycle_write = is_analyst or is_coordinator
    can_convert_role = is_analyst or is_coordinator or is_super_admin
    is_owner = alert.assignee_id == request.user.id

    can_acknowledge = alert.status == Alert.STATUS_NEW and can_lifecycle_write
    can_assign_self = (
        alert.status in (Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED)
        and can_lifecycle_write
    )
    can_assign_others = (
        alert.status in (Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_REOPENED)
        and is_coordinator
    )
    can_reassign = alert.status == Alert.STATUS_ASSIGNED and is_coordinator
    can_resolve = alert.status == Alert.STATUS_ASSIGNED and (is_owner or is_coordinator)
    can_reopen = alert.status == Alert.STATUS_RESOLVED and can_lifecycle_write
    can_convert = (
        alert.status in (Alert.STATUS_ACKNOWLEDGED, Alert.STATUS_ASSIGNED, Alert.STATUS_REOPENED)
        and can_convert_role
        and incident is None
    )

    assignable_analysts = User.objects.none()
    if can_assign_others or can_reassign:
        assignable_analysts = User.objects.filter(
            analyst_profile__tenant=alert.project.tenant,
            analyst_profile__role__in=[
                AnalystProfile.ROLE_ANALYST,
                AnalystProfile.ROLE_TENANT_ADMIN,
            ],
            is_active=True,
        ).order_by("username")
        if can_reassign and alert.assignee_id:
            assignable_analysts = assignable_analysts.exclude(pk=alert.assignee_id)

    has_any_action = any([
        can_acknowledge,
        can_assign_self,
        can_assign_others,
        can_reassign,
        can_resolve,
        can_reopen,
        can_convert,
    ])

    return render(request, "analytics/alert_detail.html", {
        "active_nav": "peringatan",
        "alert": alert,
        "transitions": transitions,
        "incident": incident,
        "can_acknowledge": can_acknowledge,
        "can_assign_self": can_assign_self,
        "can_assign_others": can_assign_others,
        "can_reassign": can_reassign,
        "can_resolve": can_resolve,
        "can_reopen": can_reopen,
        "can_convert": can_convert,
        "has_any_action": has_any_action,
        "assignable_analysts": assignable_analysts,
    })


@require_page("insiden")
@require_writer_role
@require_POST
def alert_acknowledge(request, alert_id):
    """FR-LC-004: Acknowledge alert melalui service layer."""
    from .models import Alert

    alert = _get_alert(request, alert_id)
    note = (request.POST.get("note") or "").strip()
    try:
        services.acknowledge_alert(alert.pk, request.user, note=note)
    except Alert.DoesNotExist:
        raise Http404("Peringatan tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except TanggapError as exc:
        messages.error(request, str(exc))
    else:
        record_audit_entry(
            actor_label=_actor(request),
            action="Mengakui peringatan (acknowledge)",
            target=alert.title,
        )
        messages.success(request, "Peringatan berhasil diakui.")
    return redirect("analytics:alert_detail", alert_id=alert.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def alert_assign(request, alert_id):
    """FR-AS-001, FR-AS-002, FR-AS-006: Assign / reassign alert melalui service layer."""
    from .models import Alert

    User = get_user_model()
    alert = _get_alert(request, alert_id)
    note = (request.POST.get("note") or "").strip()
    raw_assignee = (request.POST.get("assignee") or "").strip()

    if not raw_assignee or raw_assignee == "me":
        target_user = request.user
    elif raw_assignee.isdigit():
        target_user = User.objects.filter(pk=int(raw_assignee)).first()
    else:
        target_user = None

    if target_user is None:
        messages.error(request, "Calon pemilik peringatan tidak valid.")
        return redirect("analytics:alert_detail", alert_id=alert.pk)

    is_reassign = alert.status == Alert.STATUS_ASSIGNED
    try:
        if is_reassign:
            services.reassign_alert(alert.pk, request.user, target_user, note=note)
        else:
            services.assign_alert(alert.pk, request.user, target_user, note=note)
    except Alert.DoesNotExist:
        raise Http404("Peringatan tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except TanggapError as exc:
        messages.error(request, str(exc))
    else:
        action_label = (
            "Menugaskan ulang peringatan" if is_reassign else "Menugaskan peringatan"
        )
        record_audit_entry(
            actor_label=_actor(request),
            action=action_label,
            target=f"{alert.title} → {target_user.username}",
        )
        messages.success(
            request, f"Peringatan berhasil ditugaskan kepada {target_user.username}."
        )
    return redirect("analytics:alert_detail", alert_id=alert.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def alert_resolve(request, alert_id):
    """FR-LC-005: Selesaikan alert melalui service layer."""
    from .models import Alert

    alert = _get_alert(request, alert_id)
    note = (request.POST.get("note") or "").strip()
    try:
        services.resolve_alert(alert.pk, request.user, note=note)
    except Alert.DoesNotExist:
        raise Http404("Peringatan tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except TanggapError as exc:
        messages.error(request, str(exc))
    else:
        record_audit_entry(
            actor_label=_actor(request),
            action="Menyelesaikan peringatan (resolve)",
            target=alert.title,
        )
        messages.success(request, "Peringatan berhasil ditandai teratasi.")
    return redirect("analytics:alert_detail", alert_id=alert.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def alert_reopen(request, alert_id):
    """FR-LC-006: Buka kembali alert melalui service layer."""
    from .models import Alert

    alert = _get_alert(request, alert_id)
    note = (request.POST.get("note") or "").strip()
    try:
        services.reopen_alert(alert.pk, request.user, note=note)
    except Alert.DoesNotExist:
        raise Http404("Peringatan tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except TanggapError as exc:
        messages.error(request, str(exc))
    else:
        record_audit_entry(
            actor_label=_actor(request),
            action="Membuka kembali peringatan (reopen)",
            target=alert.title,
        )
        messages.success(request, "Peringatan dibuka kembali untuk penugasan ulang.")
    return redirect("analytics:alert_detail", alert_id=alert.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def alert_convert(request, alert_id):
    """FR-IN-001: Konversi alert menjadi Incident melalui service layer dan buka War Room."""
    from .models import Alert

    alert = _get_alert(request, alert_id)
    title = (request.POST.get("title") or "").strip() or None
    note = (request.POST.get("note") or "").strip()
    try:
        incident = services.convert_alert_to_incident(
            alert.pk, request.user, title=title, note=note
        )
    except Alert.DoesNotExist:
        raise Http404("Peringatan tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except TanggapError as exc:
        messages.error(request, str(exc))
        return redirect("analytics:alert_detail", alert_id=alert.pk)

    record_audit_entry(
        actor_label=_actor(request),
        action="Mengonversi peringatan menjadi insiden",
        target=f"{alert.title} → Incident #{incident.pk}",
    )
    messages.success(request, f"Peringatan dikonversi menjadi Insiden #{incident.pk}.")
    return redirect("analytics:war_room_incident", incident_id=incident.pk)


@require_page("insiden")
def insiden(request):
    """Incident board: candidates and confirmed incidents as cards."""
    board = selectors.incident_board(
        request,
        window=request.GET.get("periode", "7"),
        opd_slug=request.GET.get("opd", ""),
        severity=request.GET.get("severity", ""),
    )
    from .models import Incident

    return render(request, "analytics/insiden.html", {
        "active_nav": "insiden",
        "board": board,
        "severity_choices": Incident.SEVERITY_CHOICES,
        "filters": {
            "periode": request.GET.get("periode", "7"),
            "opd": request.GET.get("opd", ""),
            "severity": request.GET.get("severity", ""),
        },
    })


@require_page("insiden")
def insiden_detail(request, incident_id):
    incident = selectors.incident_detail(request, incident_id)
    if incident is None:
        raise Http404("Insiden tidak ditemukan.")

    from .models import Incident, OPD

    # Only offer transitions the engine will actually accept (FR: no skipped
    # lifecycle stages). This is a UI convenience — set_status() still enforces
    # the same rule server-side as defence in depth.
    allowed_statuses = incidents.ALLOWED_TRANSITIONS.get(incident.status, set())
    allowed_status_choices = [
        (value, label) for value, label in Incident.STATUS_CHOICES if value in allowed_statuses
    ]

    supporting = incidents.supporting_mentions(incident)
    supporting_total = supporting.count()
    return render(request, "analytics/insiden_detail.html", {
        "active_nav": "insiden",
        "incident": incident,
        "events": incident.events.all(),
        "related_mentions": supporting[:20],
        "related_total": supporting_total,
        "related_missing": max(incident.mention_count - supporting_total, 0),
        "opds": OPD.objects.filter(project=incident.project, is_active=True),
        "status_choices": Incident.STATUS_CHOICES,
        "allowed_status_choices": allowed_status_choices,
        "attribution": selectors.incident_attribution(incident),
        "escalation": escalation.latest_for(incident),
    })


@require_page("drivers")
def driver_review(request):
    """Reasons the model proposed that fit no configured driver.

    The human gate on taxonomy growth: the model may only suggest a phrase here,
    an analyst decides whether it becomes a real driver. That is what lets an
    unanticipated narrative surface without the model quietly writing its own
    vocabulary.
    """
    project = get_active_project(request)
    candidates = (
        drivers.DriverCandidate.objects.filter(
            project=project, promoted_to__isnull=True, dismissed=False
        ).order_by("-count")
        if project else []
    )
    return render(request, "analytics/driver_review.html", {
        "active_nav": "drivers",
        "candidates": candidates,
        "review_threshold": drivers.CANDIDATE_REVIEW_THRESHOLD,
        "drivers": (
            drivers.NegativeDriver.objects.filter(project=project, is_active=True)
            if project else []
        ),
        "summary": selectors.driver_summary(project) if project else None,
    })


def _get_candidate(request, candidate_id):
    project = get_active_project(request)
    return get_object_or_404(
        drivers.DriverCandidate.objects.filter(project=project), pk=candidate_id
    )


@require_page("drivers")
@require_writer_role
@require_POST
def driver_promote(request, candidate_id):
    candidate = _get_candidate(request, candidate_id)
    by = request.user.get_full_name() or request.user.username
    driver = drivers.promote_candidate(
        candidate, name=request.POST.get("name") or None, by=by
    )
    record_audit_entry(
        actor_label=by,
        action="Mempromosikan usulan alasan keluhan",
        target=f"{candidate.phrase} → {driver.name}",
    )
    messages.success(request, f"\"{driver.name}\" ditambahkan sebagai alasan keluhan.")
    return redirect("analytics:driver_review")


@require_page("drivers")
@require_writer_role
@require_POST
def driver_dismiss(request, candidate_id):
    candidate = _get_candidate(request, candidate_id)
    drivers.dismiss_candidate(candidate)
    record_audit_entry(
        actor_label=request.user.get_full_name() or request.user.username,
        action="Menolak usulan alasan keluhan",
        target=candidate.phrase,
    )
    messages.success(request, "Usulan ditolak dan tidak akan muncul kembali.")
    return redirect("analytics:driver_review")


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_escalation(request, incident_id):
    """Recompute an incident's escalation score on demand."""
    incident = _get_incident(request, incident_id)
    assessment = escalation.assess_incident(incident)
    messages.success(
        request,
        f"Skor eskalasi diperbarui: {assessment.score}/100 "
        f"({assessment.get_tier_display()}).",
    )
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_promote(request, incident_id):
    incident = _get_incident(request, incident_id)
    incidents.promote(incident, by=_actor(request))
    messages.success(request, "Kandidat dikonfirmasi sebagai insiden.")
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_assign(request, incident_id):
    from .models import OPD

    incident = _get_incident(request, incident_id)
    opd = get_object_or_404(
        OPD.objects.filter(project=incident.project), pk=request.POST.get("opd")
    )
    incidents.assign(incident, opd, by=_actor(request))
    messages.success(request, f"Insiden ditugaskan ke {opd}.")
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_status(request, incident_id):
    incident = _get_incident(request, incident_id)
    try:
        incidents.set_status(incident, request.POST.get("status", ""), by=_actor(request))
        messages.success(request, "Status insiden diperbarui.")
    except incidents.InvalidTransition as exc:
        messages.error(request, str(exc))
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_note(request, incident_id):
    incident = _get_incident(request, incident_id)
    description = (request.POST.get("description") or "").strip()
    if not description:
        messages.error(request, "Catatan tidak boleh kosong.")
    else:
        incidents.log_note(incident, description, by=_actor(request))
        messages.success(request, "Catatan ditambahkan ke lini masa.")
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_GET
def war_room_incident(request, incident_id):
    """War Room insiden dengan lini masa gabungan AlertTransition + IncidentEvent (FR-IN-004, FR-IN-007)."""
    from .models import Incident

    incident = get_object_or_404(
        scope_to_tenant(
            Incident.objects.select_related(
                "project", "alert", "alert__assignee", "assigned_opd", "regency"
            ),
            request,
        ),
        pk=incident_id,
    )

    try:
        timeline = services.get_war_room_timeline(incident.pk, request.user)
    except Incident.DoesNotExist:
        raise Http404("Insiden tidak ditemukan.")

    alert_detail_url = None
    if incident.alert_id:
        try:
            alert_detail_url = reverse("analytics:alert_detail", args=[incident.alert_id])
        except NoReverseMatch:
            alert_detail_url = None

    profile = getattr(request.user, "analyst_profile", None)
    can_add_note = bool(
        profile
        and profile.role in (
            AnalystProfile.ROLE_ANALYST,
            AnalystProfile.ROLE_TENANT_ADMIN,
            AnalystProfile.ROLE_SUPER_ADMIN,
        )
    )

    return render(request, "analytics/war_room_incident.html", {
        "active_nav": "insiden",
        "incident": incident,
        "timeline": timeline,
        "can_add_note": can_add_note,
        "alert_detail_url": alert_detail_url,
    })


@require_page("insiden")
@require_writer_role
@require_POST
def war_room_incident_note(request, incident_id):
    """Tambah catatan koordinasi ke lini masa War Room melalui service layer (FR-IN-005)."""
    from .models import Incident

    incident = _get_incident(request, incident_id)
    body = request.POST.get("body", "")
    try:
        services.add_incident_note(incident.pk, request.user, body)
    except Incident.DoesNotExist:
        raise Http404("Insiden tidak ditemukan.")
    except PermissionDeniedError as exc:
        raise PermissionDenied(str(exc))
    except ValueError as exc:
        messages.error(request, str(exc))
    else:
        record_audit_entry(
            actor_label=_actor(request),
            action="Menambah catatan di War Room insiden",
            target=incident.title,
        )
        messages.success(request, "Catatan ditambahkan ke lini masa War Room.")
    return redirect("analytics:war_room_incident", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_response_generate(request, incident_id):
    incident = _get_incident(request, incident_id)
    actor = _actor(request)
    incidents.generate_response(incident, by=actor)
    record_audit_entry(
        actor_label=actor,
        action="Menyusun draf tanggapan insiden",
        target=incident.title,
    )
    messages.success(
        request,
        "Draf tanggapan disusun. Wajib ditinjau manusia sebelum dikeluarkan ke publik.",
    )
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_response_save(request, incident_id):
    incident = _get_incident(request, incident_id)
    text = (request.POST.get("draft_response") or "").strip()
    if not text:
        messages.error(request, "Teks tanggapan tidak boleh kosong.")
    else:
        actor = _actor(request)
        incidents.edit_response(incident, text, by=actor)
        record_audit_entry(
            actor_label=actor,
            action="Menyunting draf tanggapan insiden",
            target=incident.title,
        )
        messages.success(request, "Suntingan tanggapan disimpan.")
    return redirect("analytics:insiden_detail", incident_id=incident.pk)


@require_page("insiden")
@require_writer_role
@require_POST
def insiden_refresh(request):
    project = get_active_project(request)
    if project is None:
        messages.error(request, "Tidak ada proyek aktif.")
    else:
        touched = incidents.refresh_candidates(project)
        messages.success(request, f"{len(touched)} kandidat insiden diperbarui.")
    return redirect("analytics:insiden")


@login_not_required
@require_GET
def push_service_worker(request):
    """Serve the worker at the origin root so it can cover every dashboard URL."""
    response = render(
        request,
        "core/push_service_worker.js",
        content_type="application/javascript",
    )
    response["Service-Worker-Allowed"] = "/"
    response["Cache-Control"] = "no-cache"
    return response


@login_required
@require_POST
def push_subscribe(request):
    project = get_active_project(request)
    if project is None:
        return JsonResponse({"error": "Proyek aktif tidak ditemukan."}, status=404)
    try:
        payload = json.loads(request.body or b"{}")
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Payload JSON tidak valid."}, status=400)
    endpoint = str(payload.get("endpoint") or "").strip()
    keys = payload.get("keys") or {}
    p256dh = str(keys.get("p256dh") or "").strip()
    auth = str(keys.get("auth") or "").strip()
    parsed = urlsplit(endpoint)
    if parsed.scheme != "https" or not parsed.hostname:
        return JsonResponse({"error": "Endpoint push HTTPS tidak valid."}, status=400)
    if not p256dh or not auth or len(endpoint) > 1000:
        return JsonResponse({"error": "Kunci subscription tidak lengkap."}, status=400)

    subscription = BrowserPushSubscription.objects.filter(endpoint=endpoint).first()
    if subscription is not None and subscription.user_id != request.user.id:
        return JsonResponse({"error": "Endpoint sudah terdaftar."}, status=409)
    if subscription is None:
        subscription = BrowserPushSubscription(endpoint=endpoint)
    subscription.project = project
    subscription.user = request.user
    subscription.p256dh = p256dh
    subscription.auth = auth
    subscription.is_active = True
    subscription.save()
    return JsonResponse({"status": "subscribed"})


@login_required
@require_POST
def push_unsubscribe(request):
    project = get_active_project(request)
    try:
        payload = json.loads(request.body or b"{}")
    except (TypeError, json.JSONDecodeError):
        return JsonResponse({"error": "Payload JSON tidak valid."}, status=400)
    endpoint = str(payload.get("endpoint") or "").strip()
    queryset = BrowserPushSubscription.objects.filter(
        project=project, user=request.user, is_active=True
    )
    if endpoint:
        queryset = queryset.filter(endpoint=endpoint)
    queryset.update(is_active=False)
    return JsonResponse({"status": "unsubscribed"})
