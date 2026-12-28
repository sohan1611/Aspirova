"""Exercise the post-commit command wiring with no real engine or network."""

from collections import namedtuple
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from sqlalchemy.engine import Engine

from pipeline import company_ranks
from pipeline.revalidate import COMPANY_PATHS, PROGRAMME_PATHS
from scripts import (
    backfill_competition_signals,
    backfill_country,
    backfill_description_structure,
    backfill_destination_facts,
    backfill_eligibility_facts,
    backfill_new_grad_category,
    backfill_opportunity_skills,
    backfill_primary_source,
    backfill_role_rank,
    backfill_role_signals,
    backfill_summaries,
    backfill_unstop_fields,
    backfill_unstop_location,
    cleanup_expired_competitions,
    compute_hidden,
    enrich_worker,
    expire_missing,
    fix_encoding,
    fix_garbage_deadlines,
    import_calendar,
    refresh_calendar,
    reopen_rolling_ttl,
    reopen_windowed_source_closures,
    seed_boards_batch,
    seed_companies,
    seed_plans,
    seed_programmes,
    seed_recruitee,
    seed_workable,
    verify_programmes,
)


@pytest.mark.parametrize("module", [compute_hidden, expire_missing, enrich_worker])
@pytest.mark.parametrize("commit_succeeds", [True, False])
def test_listing_jobs_notify_committed_slugs_only(monkeypatch, module, commit_succeeds):
    events = Mock()
    session = Mock()
    session.commit.side_effect = events.commit if commit_succeeds else RuntimeError("write failed")
    monkeypatch.setattr(module, "make_engine", Mock())
    monkeypatch.setattr(module, "Session", lambda _: nullcontext(session))
    monkeypatch.setattr(module, "notify_changed", events.notify)
    monkeypatch.setattr("sys.argv", [module.__name__])

    def write(session, *, changed_slugs, **kwargs):
        if module is enrich_worker:
            session.commit()
        changed_slugs.add("role")
        return 1

    if module is expire_missing:
        monkeypatch.setattr(module, "expire_missing_opportunities", write)
        monkeypatch.setattr(module, "retire_dead_board_listings", lambda *a, **kw: {})
        monkeypatch.setattr(module, "retire_rolling_window_listings", lambda *_: {})
    elif module is enrich_worker:
        monkeypatch.setattr(module, "enrich_pending", write)
    else:
        monkeypatch.setattr(module, "recompute_hidden", write)

    if not commit_succeeds:
        with pytest.raises(RuntimeError, match="write failed"):
            module.main()
        events.notify.assert_not_called()
    else:
        module.main()
        assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
        events.notify.assert_called_once_with({"role"})


@pytest.mark.parametrize(
    ("module", "paths", "landing"),
    [
        (import_calendar, PROGRAMME_PATHS, False),
        (refresh_calendar, PROGRAMME_PATHS, False),
        (seed_programmes, PROGRAMME_PATHS, False),
        (verify_programmes, PROGRAMME_PATHS, False),
        (seed_plans, ("/pricing",), False),
        (seed_companies, COMPANY_PATHS, True),
        (seed_recruitee, COMPANY_PATHS, True),
        (seed_workable, COMPANY_PATHS, True),
    ],
)
def test_catalogue_owners_notify_after_commit(monkeypatch, module, paths, landing):
    events = Mock()
    session = Mock()
    session.commit.side_effect = events.commit
    monkeypatch.setattr(module, "make_engine", Mock())
    monkeypatch.setattr(module, "Session", lambda _: nullcontext(session))
    monkeypatch.setattr(module, "notify_changed", events.notify)
    if module is refresh_calendar:
        monkeypatch.setattr(
            module, "refresh_calendar", lambda *a: {"errors": 0, "verification": {}}
        )
        monkeypatch.setattr(module, "public_client", lambda: nullcontext(Mock()))
        monkeypatch.setattr(
            module,
            "reconcile_calendar",
            lambda *a, **kw: SimpleNamespace(pending_import=0, unexplained=0, to_dict=lambda: {}),
        )
    elif module is import_calendar:
        monkeypatch.setattr(module, "import_calendar", lambda *a: {})
    elif module is seed_programmes:
        monkeypatch.setattr(module, "_seed_with_session", lambda *a, **kw: (0, 1, 0, 0, 0))
    elif module is verify_programmes:
        monkeypatch.setattr("sys.argv", [module.__name__, "--apply"])
        monkeypatch.setattr(
            module, "verify_programmes", lambda *a, **kw: SimpleNamespace(closed_updated=1)
        )
        monkeypatch.setattr(module, "_print_report", Mock())
    elif module is seed_plans:
        session.scalar.return_value = None
    elif module is seed_companies:
        monkeypatch.setattr(
            module,
            "_ADAPTER_SOURCES",
            {"ats": ("ats", "ATS", "https://example.com", [("co", "Company", "example.com")])},
        )
        monkeypatch.setattr(module, "_AGGREGATOR_SOURCES", {})
        session.scalar.return_value = None
    elif module is seed_recruitee:
        monkeypatch.setattr(module, "upsert_source", lambda _: True)
        monkeypatch.setattr(module, "upsert_company", lambda *_: True)
    elif module is seed_workable:
        monkeypatch.setattr(module, "upsert_company", lambda _: (SimpleNamespace(id=1), True))
        monkeypatch.setattr(module, "upsert_source", lambda _: (SimpleNamespace(id=2), True))

    if hasattr(module, "main"):
        module.main()
    else:
        module.seed()
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
    event = events.notify.call_args
    assert event.args == ((),)
    assert event.kwargs.get("landing", True) is landing
    assert event.kwargs["paths"] == paths


def test_prune_notifies_only_after_a_batch_commit(monkeypatch):
    module = cleanup_expired_competitions
    events = Mock()
    session = Mock()
    session.commit.side_effect = events.commit
    session.scalars.side_effect = [SimpleNamespace(all=lambda: [1]), SimpleNamespace(all=list)]
    monkeypatch.setattr(module, "_delete_opportunity_batch", lambda *a: ["role"])
    monkeypatch.setattr(module, "notify_changed", events.notify)
    query = Mock()
    assert module._delete_in_batches(session, query, batch_size=2, commit_each_batch=True) == 1
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
    events.notify.assert_called_once_with(["role"])


@pytest.mark.parametrize("dry_run", [True, False])
def test_destination_backfill_notifies_only_written_slugs(monkeypatch, dry_run):
    module = backfill_destination_facts
    events = Mock()
    bind, connection, session = Mock(), Mock(), Mock()
    bind.connect.return_value.execution_options.return_value = nullcontext(connection)

    @contextmanager
    def transaction():
        yield
        events.transaction_complete()

    row = SimpleNamespace(
        id=1,
        apply_url="https://example.com/apply",
        primary_source="source",
        company_id=None,
        destination_facts=None,
        domain=None,
        ats_type=None,
        ats_board_id=None,
    )
    connection.begin.side_effect = transaction
    session.execute.side_effect = [SimpleNamespace(all=lambda: [row]), SimpleNamespace(all=list)]
    session.scalars.return_value = ["role"]
    monkeypatch.setattr(module, "Session", lambda **_: nullcontext(session))
    monkeypatch.setattr(module, "needs_backfill", lambda *a, **kw: True)
    monkeypatch.setattr(module, "refresh_destination_facts", lambda *a, **kw: {})
    monkeypatch.setattr(module, "notify_changed", events.notify)

    assert module.backfill_destination_facts(bind, dry_run=dry_run)["updated"] == int(not dry_run)
    if dry_run:
        events.notify.assert_not_called()
        session.scalars.assert_not_called()
    else:
        events.notify.assert_called_once_with(["role"])
        assert [call[0] for call in events.mock_calls] == [
            "transaction_complete",
            "notify",
            "transaction_complete",
        ]


@pytest.mark.parametrize("module", [reopen_rolling_ttl, reopen_windowed_source_closures])
def test_closure_repair_notifies_after_commit(monkeypatch, module):
    events = Mock()
    engine, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    monkeypatch.setattr(module, "make_engine", lambda: engine)
    monkeypatch.setattr(module, "Session", lambda _: nullcontext(session))
    monkeypatch.setattr(module, "notify_opportunity_catalog", events.notify)
    if module is reopen_rolling_ttl:
        monkeypatch.setattr(
            module, "reopen_rolling_ttl", lambda *a, **kw: module.ReopenResult(reopened=1)
        )
        module.main(["--apply", "--closed-on", "2026-11-01"])
    else:
        monkeypatch.setattr(module, "affected_count", lambda *a, **kw: 1)
        monkeypatch.setattr(module, "affected_by_source", lambda *a, **kw: [])
        monkeypatch.setattr(module, "sample_rows", lambda *a, **kw: [])
        monkeypatch.setattr(module, "reopen", lambda *a, **kw: 1)
        monkeypatch.setattr("sys.argv", [module.__name__, "--apply"])
        module.main()
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]


@pytest.mark.parametrize(
    "module",
    [
        backfill_competition_signals,
        backfill_new_grad_category,
        backfill_role_signals,
        backfill_unstop_fields,
    ],
)
@pytest.mark.parametrize("apply", [False, True])
def test_listing_metadata_backfills_notify_committed_rows(monkeypatch, module, apply):
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    row = SimpleNamespace(
        id=1,
        slug="role",
        category="internship",
        primary_source="example",
        payload={},
        meta={},
        location="India",
        country="IN",
        is_remote=False,
        title="Student role",
        _mapping={},
    )
    results = [SimpleNamespace(all=lambda: [row])]
    if apply:
        results.append(SimpleNamespace(rowcount=1))
    results.append(SimpleNamespace(all=list))
    session.execute.side_effect = results
    monkeypatch.setattr(module, "notify_changed", events.notify)
    if module is backfill_competition_signals:
        monkeypatch.setattr(module, "transform_meta", lambda *a: {"prize_inr": 100})
    elif module is backfill_new_grad_category:
        monkeypatch.setattr(module, "is_candidate", lambda _: True)
        monkeypatch.setattr(module, "transform_row", lambda *a: {"category": "job"})
    elif module is backfill_role_signals:
        monkeypatch.setattr(module, "transform_row", lambda _: {"meta": {"part_time": True}})
    else:
        monkeypatch.setattr(
            module, "transform_row", lambda before, _: {**before, "is_remote": True}
        )

    getattr(module, module.__name__.split(".")[-1])(session, apply=apply)
    if apply:
        assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
        events.notify.assert_called_once_with(["role"])
    else:
        events.notify.assert_not_called()
        session.rollback.assert_called_once_with()


@pytest.mark.parametrize("apply", [False, True])
def test_unstop_location_backfill_notifies_committed_rows(monkeypatch, apply):
    module = backfill_unstop_location
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    row = SimpleNamespace(slug="role", location="Online", country=None)
    adapter = Mock()
    adapter.parse.return_value = SimpleNamespace(location="Delhi, India")
    monkeypatch.setattr(module, "UnstopAdapter", lambda: adapter)
    monkeypatch.setattr(module, "_raw_listing_for_parse", lambda raw: raw)
    monkeypatch.setattr(module, "_unstop_opportunity_batches", lambda *a, **kw: [[(row, None)]])
    monkeypatch.setattr(module, "notify_changed", events.notify)

    module.backfill_unstop_location(session, apply=apply)
    if apply:
        assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
        events.notify.assert_called_once_with(["role"])
    else:
        events.notify.assert_not_called()
        session.rollback.assert_called_once_with()


@pytest.mark.parametrize("module", [backfill_country, backfill_primary_source])
def test_bulk_provenance_backfills_notify_returned_slugs(monkeypatch, module):
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    slug_rows = SimpleNamespace(all=lambda: ["role"])
    empty = SimpleNamespace(all=list)
    if module is backfill_country:
        row = namedtuple("Row", "id location")(1, "India")
        session.execute.side_effect = [SimpleNamespace(all=lambda: [row]), empty]
        session.scalars.return_value = slug_rows
        monkeypatch.setattr(module, "derive_country", lambda _: "IN")
    else:
        session.scalars.side_effect = [SimpleNamespace(all=lambda: [1]), slug_rows, empty]
    monkeypatch.setattr(module, "notify_changed", events.notify)

    assert getattr(module, module.__name__.split(".")[-1])(session, commit_each_batch=True) == 1
    events.notify.assert_called_once_with(["role"])
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]


@pytest.mark.parametrize(
    "module", [backfill_description_structure, backfill_opportunity_skills, backfill_summaries]
)
def test_content_backfills_notify_after_commit(monkeypatch, module):
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    row = SimpleNamespace(
        id=1,
        slug="role",
        title="Graduate role",
        company_id=None,
        description_raw="A single line",
        summary=None,
        meta={},
        skills=[],
    )
    if module is backfill_description_structure:
        source = SimpleNamespace(adapter_key="example")
        adapter = Mock()
        adapter.parse.return_value = SimpleNamespace(description_raw="Requirements\n- Python")
        monkeypatch.setattr(module, "_active_opportunity_batches", lambda *a, **kw: [[row]])
        monkeypatch.setattr(module, "_raw_rows_by_opportunity", lambda *a: {1: [(None, source)]})
        monkeypatch.setattr(module, "_companies_by_id", lambda *a: {})
        monkeypatch.setattr(module, "_adapter_cache_key", lambda *a: ("example", None, None))
        monkeypatch.setattr(
            module,
            "_construct_adapter",
            lambda *a: SimpleNamespace(adapter=adapter, used_placeholder_board_token=False),
        )
        monkeypatch.setattr(module, "_raw_listing_for_parse", lambda *a: None)
        monkeypatch.setattr(module, "_close_adapter_clients", lambda _: None)
    elif module is backfill_opportunity_skills:
        session.execute.side_effect = [
            SimpleNamespace(all=lambda: [(row, None)]),
            SimpleNamespace(all=list),
        ]
        monkeypatch.setattr(module, "extract_opportunity_skills", lambda *a, **kw: ["Python"])
    else:
        monkeypatch.setattr(module, "_matching_count", lambda _: 1)
        monkeypatch.setattr(module, "_matching_batches", lambda *a, **kw: [[row]])
        monkeypatch.setattr(module, "summarise_description", lambda *a, **kw: "A real summary")
    monkeypatch.setattr(module, "notify_changed", events.notify)

    getattr(module, module.__name__.split(".")[-1])(session, apply=True)
    events.notify.assert_called_once_with(["role"])
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]


@pytest.mark.parametrize("module", [backfill_eligibility_facts, backfill_role_rank])
def test_backfill_defers_notifications_for_caller_owned_transactions(monkeypatch, module):
    for bind in (Mock(spec=Engine), Mock()):
        events, session = Mock(), Mock()

        @contextmanager
        def transaction():
            yield
            events.transaction_complete()

        empty = SimpleNamespace(all=list)
        row = SimpleNamespace(
            id=1, title="Student role", description_raw="", meta={}, location=None, is_remote=False
        )
        if module is backfill_eligibility_facts:
            session.execute.side_effect = [SimpleNamespace(all=lambda: [row]), empty]
            session.scalars.return_value = SimpleNamespace(all=lambda: ["role"])
            monkeypatch.setattr(module, "extract_eligibility_facts", lambda *a, **kw: {})
        else:
            session.scalars.side_effect = [
                SimpleNamespace(all=lambda: [1]),
                SimpleNamespace(all=lambda: ["role"]),
                empty,
            ]
        session.scalar.return_value = 0
        session.begin.side_effect = transaction
        monkeypatch.setattr(module, "Session", lambda *a, **kw: nullcontext(session))
        monkeypatch.setattr(module, "_set_timeouts", lambda _: None)
        monkeypatch.setattr(module, "notify_changed", events.notify)

        assert getattr(module, module.__name__.split(".")[-1])(bind)["updated"] == 1
        if isinstance(bind, Engine):
            events.notify.assert_called_once_with(["role"])
            assert [call[0] for call in events.mock_calls[:2]] == ["transaction_complete", "notify"]
        else:
            events.notify.assert_not_called()


@pytest.mark.parametrize(
    "match, field",
    [(company_ranks.match_forbes, "global_rank"), (company_ranks.match_prestige, "prestige_rank")],
)
def test_rank_refresh_notifies_changed_batches(monkeypatch, match, field):
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    company = SimpleNamespace(name="Company", **{field: None})
    monkeypatch.setattr(company_ranks, "_load_rows", lambda *a, **kw: [])
    monkeypatch.setattr(company_ranks, "_batches", lambda *a, **kw: [[company], [company]])
    monkeypatch.setattr(company_ranks, "_rank_for_company", lambda *a, **kw: 1)
    monkeypatch.setattr(company_ranks, "notify_changed", events.notify)

    match(session)
    events.notify.assert_called_once_with(())
    assert [call[0] for call in events.mock_calls] == ["commit", "notify", "commit"]


def test_board_seeding_notifies_company_surfaces_after_commit(monkeypatch):
    module = seed_boards_batch
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    session.scalars.return_value.all.return_value = []
    candidate = module.BoardCandidate("Company", "greenhouse", "company", "example.com")
    monkeypatch.setattr(
        module,
        "verify_candidates",
        lambda *a, **kw: [SimpleNamespace(accepted=True, health="ok", candidate=candidate)],
    )
    monkeypatch.setattr(module, "notify_changed", events.notify)

    assert module.run_batch(session, [candidate], apply=True).inserted == [candidate]
    events.notify.assert_called_once_with((), paths=COMPANY_PATHS)
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]


def test_fix_encoding_notifies_company_and_opportunity_surfaces(monkeypatch):
    module = fix_encoding
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    monkeypatch.setattr(module, "_batches", lambda *a, **kw: [[None]])
    monkeypatch.setattr(module, "_fix_opportunities", lambda *a, **kw: 1)
    monkeypatch.setattr(module, "_fix_companies", lambda *a, **kw: 1)
    monkeypatch.setattr(module, "notify_changed", events.notify)

    assert module.fix_encoding(session) == 2
    assert [call[0] for call in events.mock_calls] == ["commit", "notify", "commit", "notify"]


@pytest.mark.parametrize("module", [backfill_summaries, fix_garbage_deadlines])
def test_catalogue_repair_notifies_after_commit(monkeypatch, module):
    events, session = Mock(), Mock()
    session.commit.side_effect = events.commit
    monkeypatch.setattr(module, "notify_opportunity_catalog", events.notify)
    if module is backfill_summaries:
        monkeypatch.setattr(module, "boilerplate_summaries", lambda _: [("summary", 2, 2)])
        assert module.prune_boilerplate(session, apply=True) == (1, 2)
    else:
        monkeypatch.setattr(module, "make_engine", Mock())
        monkeypatch.setattr(module, "Session", lambda _: nullcontext(session))
        monkeypatch.setattr(module, "garbage_deadline_count", lambda *a, **kw: 1)
        monkeypatch.setattr(module, "garbage_deadline_sample", lambda *a, **kw: [])
        monkeypatch.setattr(module, "fix_garbage_deadlines", lambda *a, **kw: 1)
        monkeypatch.setattr("sys.argv", [module.__name__, "--apply"])
        module.main()
    assert [call[0] for call in events.mock_calls] == ["commit", "notify"]
