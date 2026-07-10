from types import SimpleNamespace
from unittest.mock import Mock, patch

import main
from crawler.chat_crawler import CrawlResult


class FakeName:
    def __init__(self, value):
        self.value = value

    def count(self):
        return 1

    def inner_text(self):
        return self.value


class FakeSession:
    def __init__(self, value, *, activate_on_click=True):
        self.value = value
        self.clicked = False
        self.activate_on_click = activate_on_click
        self.attrs = {}

    def locator(self, selector):
        assert selector == ".username"
        return FakeName(self.value)

    def click(self):
        self.clicked = True
        if self.activate_on_click:
            self.attrs["aria-selected"] = "true"

    def get_attribute(self, name):
        return self.attrs.get(name)


class FakePage:
    def __init__(self, names, *, activate_on_click=True):
        self.sessions = [
            FakeSession(name, activate_on_click=activate_on_click) for name in names
        ]

    def locator(self, selector):
        if selector == ".sessionlist":
            return SimpleNamespace(all=lambda: self.sessions)
        return SimpleNamespace(all=lambda: [])

    def wait_for_timeout(self, milliseconds):
        pass


class FakeDb:
    def __init__(self, *, existing=True, messages=None):
        self.existing = existing
        self.messages = messages or []
        self.marked = []

    def query_messages(self, group_id, limit, order="desc"):
        if limit == 1:
            return [{"id": 999}] if self.existing else []
        return list(self.messages)

    def get_messages_by_ids(self, ids):
        wanted = set(ids)
        return [message for message in self.messages if message["id"] in wanted]

    def mark_reply_processed(self, ids):
        self.marked.extend(ids)


def _message(message_id=1):
    return {
        "id": message_id,
        "sender_id": "other-user",
        "sender_name": "群友",
        "content": "这是一个值得澄清的观点",
        "send_time": "2026-07-10 12:00:00",
    }


def setup_function():
    main._REPLY_RETRY_IDS.clear()


def test_exact_group_selection_fails_closed_when_missing_or_duplicated():
    missing = FakePage(["别的群"])
    duplicate = FakePage(["目标群", "目标群"])
    assert main._select_exact_group(missing, "目标群") is False
    assert main._select_exact_group(duplicate, "目标群") is False
    assert not any(session.clicked for session in duplicate.sessions)


def test_exact_group_selection_clicks_only_unique_exact_match():
    page = FakePage(["目标群备份", " 目标群 "])
    assert main._select_exact_group(page, "目标群") is True
    assert page.sessions[0].clicked is False
    assert page.sessions[1].clicked is True


def test_exact_group_selection_rejects_click_without_post_click_evidence():
    page = FakePage(["目标群"], activate_on_click=False)
    assert main._select_exact_group(page, "目标群") is False
    assert page.sessions[0].clicked is True


def test_first_empty_database_crawl_is_marked_as_baseline():
    db = FakeDb(existing=False, messages=[_message(1), _message(2)])
    result = CrawlResult(inserted_ids=[1, 2])
    with patch.object(main, "crawl_single_round", return_value=result), patch.object(
        main, "auto_reply_pipeline"
    ) as ai:
        main._crawl_and_auto_reply(db)
    assert db.marked == [1, 2]
    ai.assert_not_called()


def test_draft_mode_processes_only_current_inserted_ids(capsys):
    db = FakeDb(existing=True, messages=[_message(1), _message(2)])
    result = CrawlResult(inserted_ids=[2])
    suggestion = {"should_reply": True, "reason": "事实澄清", "comeback": "建议先核对事实。"}
    with patch.object(main, "crawl_single_round", return_value=result), patch.object(
        main, "auto_reply_pipeline", return_value=suggestion
    ):
        main._crawl_and_auto_reply(db, auto_send=False)
    assert db.marked == [2]
    assert "message_id=2" in capsys.readouterr().out


def test_failed_send_is_not_marked_and_is_queued_for_process_retry():
    db = FakeDb(existing=True, messages=[_message(3)])
    result = CrawlResult(inserted_ids=[3])
    suggestion = {"should_reply": True, "reason": "事实澄清", "comeback": "建议先核对事实。"}
    with patch.object(main, "crawl_single_round", return_value=result), patch.object(
        main, "auto_reply_pipeline", return_value=suggestion
    ), patch.object(main, "_send_to_chat", return_value=False):
        main._crawl_and_auto_reply(db, auto_send=True)
    assert db.marked == []
    assert 3 in main._REPLY_RETRY_IDS


def test_auto_send_requires_auto_reply_flag():
    args = main.build_parser().parse_args(["run", "--auto-send"])
    assert args.auto_send is True
    assert args.auto_reply is False


def _run_with_mocked_runtime(args):
    scheduler = Mock()
    scheduler.is_running.return_value = False
    with patch.object(main, "validate_weibo_settings"), patch.object(
        main, "get_ai_settings"
    ) as get_ai_settings, patch.object(main, "get_cookies"), patch.object(
        main, "DatabaseManager"
    ), patch.object(main, "TaskScheduler", return_value=scheduler), patch.object(
        main, "ensure_dir"
    ), patch.object(main.signal, "signal"), patch.object(
        main.signal, "pause", side_effect=KeyboardInterrupt, create=True
    ):
        main.cmd_run(args)
    return scheduler, get_ai_settings


def test_run_defaults_to_local_crawling_without_ai_summary():
    args = main.build_parser().parse_args(["run"])
    assert args.summary is False
    assert args.notify is False

    scheduler, get_ai_settings = _run_with_mocked_runtime(args)

    get_ai_settings.assert_not_called()
    scheduler.register_crawl_job.assert_called_once()
    scheduler.register_summary_job.assert_not_called()


def test_run_summary_is_explicit_opt_in_and_registers_summary_job():
    args = main.build_parser().parse_args(["run", "--summary"])

    scheduler, get_ai_settings = _run_with_mocked_runtime(args)

    get_ai_settings.assert_called_once_with()
    scheduler.register_summary_job.assert_called_once()


def test_run_notify_requires_summary():
    args = main.build_parser().parse_args(["run", "--notify"])

    with patch.object(main, "validate_weibo_settings"):
        try:
            main.cmd_run(args)
        except ValueError as exc:
            assert "--summary" in str(exc)
        else:
            raise AssertionError("--notify without --summary must fail closed")


def test_scheduled_summary_does_not_write_markdown_or_notify_by_default():
    db = object()
    with patch.object(main, "generate_summary", return_value="summary") as generate, patch.object(
        main, "send_summary_notification"
    ) as notify:
        main._scheduled_summary(db)

    generate.assert_called_once_with(db=db, save_to_file=False)
    notify.assert_not_called()


def test_scheduled_summary_notifies_only_when_explicitly_enabled():
    db = object()
    with patch.object(main, "generate_summary", return_value="summary"), patch.object(
        main, "send_summary_notification"
    ) as notify:
        main._scheduled_summary(db, notify=True)

    notify.assert_called_once_with("summary")


def test_manual_summary_defaults_to_database_without_markdown(capsys):
    args = main.build_parser().parse_args(["summary", "--range", "today"])
    assert args.save_file is False

    database = object()
    with patch.object(main, "validate_weibo_settings"), patch.object(
        main, "get_ai_settings"
    ), patch.object(main, "DatabaseManager", return_value=database), patch.object(
        main, "generate_summary_by_range", return_value="summary"
    ) as generate:
        main.cmd_summary(args)

    generate.assert_called_once_with(
        db=database,
        range_type="today",
        save_to_file=False,
    )
    assert "summary" in capsys.readouterr().out


def test_manual_summary_writes_markdown_only_with_explicit_flag():
    args = main.build_parser().parse_args(["summary", "--save-file"])

    database = object()
    with patch.object(main, "validate_weibo_settings"), patch.object(
        main, "get_ai_settings"
    ), patch.object(main, "DatabaseManager", return_value=database), patch.object(
        main, "generate_summary_by_range", return_value="summary"
    ) as generate:
        main.cmd_summary(args)

    generate.assert_called_once_with(
        db=database,
        range_type="today",
        save_to_file=True,
    )
