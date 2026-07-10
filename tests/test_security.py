import logging
import os
from unittest.mock import Mock, patch

import pytest

import config
from ai import auto_reply, comeback
from database.db_manager import DatabaseManager
from notifier import notifier
from utils.helpers import ensure_dir
from utils.logger import SensitiveDataFilter
from utils.secure_storage import protect_bytes, unprotect_bytes


def test_runtime_paths_are_absolute_and_outside_source_tree():
    assert os.path.isabs(config.DATABASE_PATH)
    assert os.path.isabs(config.COOKIE_DIR)
    assert str(config.PROJECT_ROOT) not in config.DATABASE_PATH


def test_database_logs_do_not_disclose_absolute_path(tmp_path, caplog):
    private_path = tmp_path / "private-profile-name.db"
    with caplog.at_level(logging.INFO, logger="weibo_monitor"):
        DatabaseManager(str(private_path))
    assert str(tmp_path) not in caplog.text
    assert private_path.name not in caplog.text


@pytest.mark.parametrize(
    "url",
    [
        "http://api.deepseek.com",
        "https://localhost/hook",
        "https://127.0.0.1/hook",
        "https://169.254.169.254/latest/meta-data",
        "https://user:password@example.com/hook",
    ],
)
def test_outbound_url_rejects_unsafe_targets(url):
    with pytest.raises(ValueError):
        config.validate_outbound_url(url, allowed_hosts={"api.deepseek.com"})


def test_outbound_url_accepts_allowlisted_https_host():
    assert config.validate_outbound_url(
        "https://api.deepseek.com/v1",
        allowed_hosts={"api.deepseek.com"},
    ) == "https://api.deepseek.com/v1"


def test_custom_outbound_host_rejects_private_dns_resolution():
    resolved = [(2, 1, 6, "", ("127.0.0.1", 443))]
    with patch.object(config.socket, "getaddrinfo", return_value=resolved), pytest.raises(
        ValueError, match="私有或本地网络"
    ):
        config.validate_outbound_url(
            "https://custom.example/api",
            allowed_hosts={"api.deepseek.com"},
            allow_custom=True,
        )


def test_weibo_chat_url_is_restricted_to_official_host_and_numeric_group():
    with patch.object(config, "WEIBO_GROUP_ID", "-101"), patch.object(
        config,
        "WEIBO_CHAT_URL",
        "https://api.weibo.com/chat/#/chat?to_uid={group_id}",
    ):
        assert config.get_weibo_chat_url().endswith("to_uid=-101")

    with patch.object(config, "WEIBO_GROUP_ID", "../../metadata"), pytest.raises(ValueError):
        config.get_weibo_chat_url()

    with patch.object(config, "WEIBO_GROUP_ID", "101"), patch.object(
        config,
        "WEIBO_CHAT_URL",
        "https://127.0.0.1/chat/#/chat?to_uid={group_id}",
    ), pytest.raises(ValueError):
        config.get_weibo_chat_url()


def test_ensure_dir_accepts_empty_parent():
    ensure_dir("")


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI only")
def test_dpapi_roundtrip():
    secret = b"session-cookie-value"
    encrypted = protect_bytes(secret)
    assert secret not in encrypted
    assert unprotect_bytes(encrypted) == secret


def test_log_filter_redacts_common_secret_shapes():
    record = logging.LogRecord(
        "test",
        logging.INFO,
        __file__,
        1,
        "key=" + "sk-" + "abcdefghijklmnopqrstuvwxyz" + " access_token=very-secret-token",
        (),
        None,
    )
    assert SensitiveDataFilter().filter(record)
    rendered = record.getMessage()
    assert "abcdefghijklmnopqrstuvwxyz" not in rendered
    assert "very-secret-token" not in rendered
    assert "[REDACTED]" in rendered


def test_reply_json_parser_fails_closed():
    with patch.object(auto_reply, "_create_client", return_value=object()), patch.object(
        auto_reply, "_call_api", return_value="true"
    ):
        should, reason = auto_reply.should_reply("请解释一下")
        assert should is False
        assert "无效" in reason


def test_reply_json_parser_accepts_strict_boolean():
    with patch.object(auto_reply, "_create_client", return_value=object()), patch.object(
        auto_reply,
        "_call_api",
        return_value='{"should_reply": true, "reason": "可澄清事实"}',
    ):
        assert auto_reply.should_reply("请解释一下") == (True, "可澄清事实")


@pytest.mark.parametrize("value", ["访问 https://example.com", "@某人 请看"])
def test_generated_reply_rejects_links_and_mentions(value):
    with pytest.raises(ValueError):
        auto_reply.sanitize_generated_reply(value)


@pytest.mark.parametrize(
    "value",
    [
        "请联系 13800138000",
        "身份证是 11010519491231002X",
        "token=super-secret-value",
        "银行卡 6222 0200 1234 5678",
    ],
)
def test_generated_reply_rejects_pii_and_secrets(value):
    with pytest.raises(ValueError, match="个人信息或密钥"):
        auto_reply.sanitize_generated_reply(value)


def test_wecom_uses_content_payload_and_checks_business_code():
    response = Mock(status_code=200)
    response.json.return_value = {"errcode": 0}
    with patch.object(notifier, "WEBHOOK_URL", "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=x"), patch.object(
        notifier.requests, "post", return_value=response
    ) as post:
        assert notifier.send_notification("正文", "标题") is True
    payload = post.call_args.kwargs["json"]
    assert payload == {"msgtype": "markdown", "markdown": {"content": "## 标题\n正文"}}
    assert post.call_args.kwargs["allow_redirects"] is False


def test_webhook_http_200_business_error_is_failure():
    response = Mock(status_code=200)
    response.json.return_value = {"errcode": 40035}
    with patch.object(notifier, "WEBHOOK_URL", "https://oapi.dingtalk.com/robot/send?access_token=x"), patch.object(
        notifier.requests, "post", return_value=response
    ):
        assert notifier.send_notification("正文") is False


def test_comeback_retry_error_does_not_include_provider_details():
    client = Mock()
    client.chat.completions.create.side_effect = RuntimeError(
        "secret-token-value and private request fragment"
    )
    with patch.object(comeback.time, "sleep"), pytest.raises(RuntimeError) as exc:
        comeback._call_api_with_retry(client, [], max_retries=1)
    assert "secret-token-value" not in str(exc.value)
    assert exc.value.__cause__ is None
