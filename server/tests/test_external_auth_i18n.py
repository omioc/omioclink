"""第三方登录文案需要覆盖管理台、接口校验、回调与配套文档。"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.i18n import MESSAGES, SUPPORTED_LOCALES, Locale, t
from tests.conftest import admin_login
from tests.test_external_auth import (
    ADMIN,
    BASE,
    CALLBACK,
    add_provider,
    begin,
    mock_oauth,
    provider_payload,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
def test_external_error_language(client: TestClient, locale: Locale) -> None:
    response = client.post(BASE + "/auth/external/missing/start", json={}, headers={"Accept-Language": locale})
    assert response.status_code == 403
    assert response.json()["message"] == t("external.provider_disabled", locale=locale)
    assert response.headers["content-language"] == locale


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
@pytest.mark.parametrize("invalid", ["security", "builtin"])
def test_provider_validation_language(client: TestClient, locale: Locale, invalid: str) -> None:
    payload = provider_payload()
    headers = {**admin_login(client), "Accept-Language": locale}
    if invalid == "security":
        payload["authorizationParams"] = {"state": "unsafe"}
        expected = t("external.auth_override", locale=locale)
    else:
        payload["clientId"] = []
        expected = t("external.config_field", locale=locale, field="clientId")
    response = client.post(ADMIN, json=payload, headers=headers)
    assert response.status_code == 422
    assert response.json()["message"] == expected
    assert response.json()["errors"][0]["msg"] == expected


@pytest.mark.parametrize("locale", SUPPORTED_LOCALES)
@pytest.mark.parametrize("success", [True, False])
def test_browser_callback_language(client: TestClient, monkeypatch: pytest.MonkeyPatch, locale: Locale, success: bool) -> None:
    provider, _ = add_provider(client)
    mock_oauth(monkeypatch)
    _, query = begin(client, provider["id"])
    params = {"state": query["state"][0], "code": "code"} if success else {"state": query["state"][0], "error": "access_denied"}
    response = client.get(CALLBACK, params=params, headers={"Accept-Language": locale})
    assert response.status_code == 200
    assert f'lang="{locale}"' in response.text
    if success:
        assert response.url.path == BASE + "/accounts"
        assert t("sub.title", locale=locale) in response.text
    else:
        assert t("external.callback_failed", locale=locale) in response.text
        assert t("sub.title", locale=locale) in response.text
    assert response.headers["content-language"] == locale


def test_external_messages_have_no_sentence_periods() -> None:
    for key, values in MESSAGES.items():
        if not key.startswith("external."):
            continue
        for locale, text in values.items():
            assert not text.endswith(("。", ".", "．")), (key, locale)
            assert "。" not in text, (key, locale)


def test_client_external_messages_and_documentation() -> None:
    baseline: set[str] | None = None
    for locale in SUPPORTED_LOCALES:
        arb = json.loads((ROOT.parent / f"client/lib/l10n/app_{locale}.arb").read_text("utf-8"))
        keys = {key for key in arb if key.startswith("external")}
        baseline = baseline or keys
        assert keys == baseline
        for key in keys:
            assert not arb[key].endswith(("。", ".", "．")), (key, locale)
            assert "。" not in arb[key], (key, locale)
        suffix = "" if locale == "zh" else "." + locale
        doc = ROOT / f"THIRD_PARTY_LOGIN{suffix}.md"
        text = doc.read_text("utf-8")
        for term in ("client_secret_basic", "PKCE", "openid", "UserInfo", "omioclink://oauth/complete"):
            assert term in text
        for target in ("THIRD_PARTY_LOGIN.md", "THIRD_PARTY_LOGIN.en.md", "THIRD_PARTY_LOGIN.ja.md", "THIRD_PARTY_LOGIN.ko.md"):
            assert target in text
        for component in (ROOT, ROOT.parent / "client"):
            assert doc.name in (component / f"README{suffix}.md").read_text("utf-8")
        assert "/auth/external/callback" in text


def test_admin_external_dictionary_and_form() -> None:
    node = shutil.which("node")
    if node is None:
        pytest.skip("此环境未安装 Node.js；管理台脚本检查由有 Node.js 的环境执行")
    result = subprocess.run([node, str(ROOT / "tests/check_external_admin_i18n.cjs")], capture_output=True, text=True, encoding="utf-8", check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    script = (ROOT / "app/web/external-auth.js").read_text("utf-8")
    code = re.sub(r"//[^\n]*|/\*.*?\*/", "", script, flags=re.S)
    assert not re.search(r"[\u4e00-\u9fff]", code)
