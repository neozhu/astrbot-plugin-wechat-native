"""Run the shipped page in Chromium with only the AstrBot bridge replaced."""

import json
import shutil
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

VIEW = Path(__file__).resolve().parents[1] / "views" / "connection"


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(executable_path=shutil.which("chromium"))
        yield browser
        browser.close()


@pytest.fixture
def page(browser):
    page = browser.new_page(viewport={"width": 420, "height": 640})

    def asset(route):
        name = urlsplit(route.request.url).path.removeprefix("/connection/") or "index.html"
        path = (VIEW / name).resolve()
        if not path.is_relative_to(VIEW) or not path.is_file():
            route.fulfill(status=404, body="not found")
        else:
            mime = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}
            mime.update({".mjs": "text/javascript", ".wasm": "application/wasm"})
            route.fulfill(path=path, content_type=mime.get(path.suffix, "application/octet-stream"))

    page.route("http://plugin.test/**", asset)
    yield page
    page.close()


def open_view(page, bots):
    assert (VIEW / "index.html").is_file(), "missing connection Plugin View"
    page.add_init_script(
        """
        window.calls = [];
        window.pendingChecks = [];
        window.pendingQrs = [];
        window.pendingPanels = [];
        window.AstrBotPluginView = {
            ready: () => new Promise(resolve => { window.releaseReady = resolve; }),
            apiPost: (endpoint, params) => {
                window.calls.push([endpoint, params || {}]);
                if (endpoint === 'connection/login/accounts') return Promise.resolve({
                    accounts: window.accountRows || [
                        {current:true, label:'', account_id:'a', bound:true, removable:false}
                    ]
                });
                if (endpoint !== 'connection/login/start') throw new Error('unexpected endpoint');
                return Promise.resolve(window.loginStartResult || {
                    state: 'awaiting_scan', qr_available: true, qr_generation: 1
                });
            },
            apiGet: (endpoint, params) => {
                window.calls.push([endpoint, params || {}]);
                if (endpoint === 'connection/login/status') return Promise.resolve(
                    window.loginStatusResult || {
                        state: 'awaiting_scan', qr_available: true, qr_generation: 1
                    }
                );
                if (endpoint === 'connection/login/qr') {
                    if (window.deferQr) {
                        return new Promise(resolve => window.pendingQrs.push(resolve));
                    }
                    return Promise.resolve({
                        image: 'data:image/png;base64,' +
                            'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8A' +
                            'AwMCAO+aS1UAAAAASUVORK5CYII=', generation: params.generation
                    });
                }
                if (endpoint === 'connection/bots') return Promise.resolve({bots: BOTS});
                if (endpoint === 'connection/panel') {
                    if (window.panelError) return Promise.reject(new Error('PRIVATE DETAILS'));
                    if (window.deferPanel) {
                        return new Promise(resolve => window.pendingPanels.push(resolve));
                    }
                    return Promise.resolve(window.panelResult || {
                        statistics: {available: false}, config: {}
                    });
                }
                if (endpoint !== 'connection/check') throw new Error('unexpected endpoint');
                return new Promise((resolve, reject) => {
                    window.pendingChecks.push({resolve, reject});
                });
            }
        };
    """.replace("BOTS", json.dumps(bots))
    )
    page.goto("http://plugin.test/connection/index.html")
    page.wait_for_function("typeof window.releaseReady === 'function'")


def start_check(page):
    page.evaluate("window.releaseReady({})")
    page.wait_for_function("window.pendingChecks.length === 1")


def complete(page, result, index=0):
    page.evaluate(
        "([index, result]) => window.pendingChecks[index].resolve(result)", [index, result]
    )


def test_manual_refresh_toast(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", panel_result())
    start_check(page)
    online = {"state": "connected", "wechat_online": True}
    complete(page, online)
    refresh = page.locator("#test-connection")
    toast = page.locator("#panel-toast")
    expect(refresh).to_be_enabled()
    expect(toast).to_be_hidden()
    refresh.click()
    expect(toast).to_have_text("正在刷新…", timeout=1000)

    def check_theme(theme):
        page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
        expect(toast).to_have_css(
            "background-color",
            "rgb(255, 255, 255)" if theme == "light" else "rgb(17, 24, 39)",
            timeout=500,
        )
        return toast.evaluate("""node => {
          const icon = getComputedStyle(node, "::before");
          return {text: getComputedStyle(node).color, spinner: icon.borderTopColor,
                  badge: [icon.color, icon.backgroundColor]};
        }""")

    light = check_theme("light")
    dark = check_theme("dark")
    assert light["text"] != dark["text"] and light["spinner"] != dark["spinner"]
    complete(page, online, 1)
    expect(toast).to_have_text("连接状态和统计已刷新")
    assert check_theme("dark")["badge"] != check_theme("light")["badge"]
    page.clock.fast_forward(3000)
    expect(toast).to_be_hidden()
    page.evaluate("window.panelError = true")
    refresh.click()
    complete(page, online, 2)
    expect(toast).to_have_text("连接状态已刷新，统计加载失败")
    expect(toast).to_have_attribute("data-state", "error")
    assert check_theme("light")["badge"] != check_theme("dark")["badge"]
    page.evaluate("window.panelError = false")
    refresh.click()
    complete(page, {"state": "failed", "reason": "连接失败"}, 3)
    expect(toast).to_have_text("统计已刷新，连接检测失败")
    page.evaluate("window.panelResult = {statistics: {available: false}}")
    refresh.click()
    complete(page, online, 4)
    expect(toast).to_have_text("连接状态已刷新，暂无统计数据", timeout=1000)


def test_four_states_single_automatic_check_and_manual_retry(page):
    open_view(page, [{"id": "native-1"}])
    expect(page.get_by_role("heading", name="WeChat Native 面板")).to_be_visible()
    expect(page.locator("#connection-status")).to_have_text("未检测")
    start_check(page)
    expect(page.locator("#connection-status")).to_have_text("检测中")
    expect(page.get_by_role("button", name="刷新")).to_be_disabled()
    complete(page, {"state": "connected", "wechat_online": True, "reason": ""})
    expect(page.locator("#connection-status")).to_have_text("已连接")
    expect(page.locator("#connection-status")).to_have_css("color", "rgb(37, 99, 235)")
    expect(page.locator("#wechat-status")).to_have_text("在线")
    expect(page.locator("#failure-reason")).to_be_hidden()
    expect(page.locator("#robot-picker")).to_be_hidden()
    page.wait_for_timeout(100)
    assert page.evaluate("window.calls") == [
        ["connection/bots", {}],
        ["connection/panel", {"bot_id": "native-1", "period": "month"}],
        ["connection/check", {"bot_id": "native-1"}],
        ["connection/login/accounts", {"bot_id": "native-1", "action": "current"}],
    ]
    page.get_by_role("button", name="刷新").click()
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(
        page, {"state": "failed", "wechat_online": None, "reason": "Native Token 无效或已过期"}, 1
    )
    expect(page.locator("#connection-status")).to_have_text("连接失败")
    expect(page.locator("#connection-status")).to_have_css("color", "rgb(220, 38, 38)")
    expect(page.locator("#wechat-status")).to_have_text("未检测")
    expect(page.locator("#failure-reason")).to_have_text("Native Token 无效或已过期")
    expect(page.get_by_role("button", name="刷新")).to_be_enabled()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_multiple_bots_selects_saved_id_and_tests_selected_bot(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    start_check(page)
    expect(page.get_by_label("机器人")).to_be_disabled()
    complete(page, {"state": "connected", "wechat_online": True, "reason": ""})
    expect(page.get_by_label("机器人")).to_be_enabled()
    page.get_by_label("机器人").select_option("native-2")
    page.wait_for_function("window.pendingChecks.length === 2")
    assert page.evaluate("window.calls.at(-1)") == ["connection/check", {"bot_id": "native-2"}]
    complete(page, {"state": "connected", "wechat_online": True, "reason": ""}, 1)
    expect(page.locator("#connection-status")).to_have_text("已连接")


def test_no_configured_robot_has_useful_empty_state(page):
    open_view(page, [])
    page.evaluate("window.releaseReady({})")
    expect(page.locator("#connection-status")).to_have_text("连接失败")
    expect(page.locator("#failure-reason")).to_have_text(
        "请先在机器人配置中保存 WeChat Native 机器人"
    )
    assert page.evaluate("window.pendingChecks.length") == 0


def test_bridge_failure_does_not_render_raw_exception(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    page.evaluate("window.pendingChecks[0].reject(new Error('SENSITIVE RAW ERROR'))")
    expect(page.locator("#failure-reason")).to_have_text(
        "检测请求失败，请确认 AstrBot 登录有效后重试"
    )
    expect(page.locator("body")).not_to_contain_text("SENSITIVE RAW ERROR")
    expect(page.get_by_role("button", name="刷新")).to_be_enabled()


def offline_result():
    return {
        "state": "connected",
        "wechat_online": False,
        "reason": "微信账号尚未登录",
        "health": "offline",
        "auth_state": "unauthenticated",
    }


def test_offline_account_identity_and_explicit_login(page):
    open_view(page, [{"id": "native-1"}])
    nickname = 'A1<img id="injected" src=x>'
    page.evaluate(
        """name => {
        window.accountRows = [
          {current:true, label:'', account_id:'wxdev', nickname:name,
           alias:'test-alias', bound:true, authenticated:false, removable:true,
           avatar:'https://invalid.example/pixel'},
          {current:false, label:'客服', account_id:'wx_other', bound:false,
           authenticated:false, removable:true}
        ];
    }""",
        nickname,
    )
    page.set_viewport_size({"width": 1280, "height": 720})
    start_check(page)
    complete(page, offline_result())
    left = page.locator("#account-manager")
    detail = page.locator("#account-detail")
    left_box = left.bounding_box()
    detail_box = detail.bounding_box()
    assert left_box["x"] + left_box["width"] < detail_box["x"]
    row = page.locator(".account-row").first
    second = page.locator(".account-row").nth(1)
    expect(row).to_contain_text(nickname)
    expect(detail).to_contain_text(nickname)
    expect(detail).not_to_contain_text("当前账号")
    expect(detail).not_to_contain_text("原账号")
    for text in ("wxdev", "test-alias", "离线", "重新登录", "移除"):
        expect(detail).to_contain_text(text)
    second.click()
    for text in ("客服", "wx_other", "未绑定", "扫码登录", "移除"):
        expect(detail).to_contain_text(text)
    expect(detail).not_to_contain_text("切换")
    row.click()
    page.locator("#overview-tab").click()
    expect(page.locator("#connection-reason")).to_be_visible()
    expect(page.locator("#failure-reason")).to_have_text("微信账号尚未登录")
    page.locator("#go-login").click()
    expect(row).to_contain_text(nickname)
    expect(page.locator("#injected, #account-list img, #account-summary img")).to_have_count(0)
    page.locator("#test-connection").click()
    page.wait_for_function("pendingChecks.length === 2")
    complete(page, offline_result(), 1)
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.evaluate("calls.some(c=>c[0].endsWith('/start'))")
    detail.get_by_text("重新登录", exact=True).click()
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.find(c=>c[0].endsWith('/start'))[1]") == {
        "bot_id": "native-1",
    }
    detail.get_by_text("收起扫码", exact=True).click()
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.locator("#login-qr").get_attribute("src")


def test_qr_scan_approval_and_account_online_confirmation(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-qr")).to_be_visible()
    expect(page.locator("#login-status")).to_contain_text("扫码")
    assert page.locator("#login-qr").get_attribute("src").startswith("data:image/png;base64,")
    page.evaluate("window.loginStatusResult = {state:'awaiting_approval', qr_available:false}")
    expect(page.locator("#login-status")).to_contain_text("手机微信中确认", timeout=4000)
    expect(page.locator("#login-qr")).to_be_hidden()
    page.evaluate("window.loginStatusResult = {state:'succeeded', qr_available:false}")
    page.wait_for_function("window.pendingChecks.length === 2", timeout=4000)
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": True,
            "health": "online",
            "auth_state": "authenticated",
        },
        1,
    )
    expect(page.locator("#login-panel")).to_be_hidden()
    expect(page.locator("#wechat-status")).to_have_text("在线")
    assert len(page.evaluate("window.calls.filter(c => c[0] === 'connection/login/start')")) == 1


def test_terminal_login_requires_explicit_retry(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("window.loginStartResult = {state:'expired',qr_available:false}")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-retry")).to_be_visible()
    expect(page.locator("#login-status")).to_contain_text("过期")
    page.get_by_role("button", name="刷新", exact=True).click()
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, offline_result(), 1)
    page.wait_for_timeout(2200)
    assert len(page.evaluate("window.calls.filter(c => c[0] === 'connection/login/start')")) == 1
    page.evaluate("""window.loginStartResult = {
        state:'awaiting_scan',qr_available:true,qr_generation:2
    }""")
    page.locator("#login-retry").click()
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("""window.calls.filter(
        c => c[0] === 'connection/login/start'
    ).at(-1)[1]""") == {
        "bot_id": "native-1",
        "retry": True,
    }


def test_login_service_rejection_survives_refresh_until_qr_retry(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""window.loginStartResult = {
        state:'failed', qr_available:false, service:'saved_device_login', service_code:-100
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-status")).to_contain_text("saved_device_login (-100)")
    page.get_by_role("button", name="刷新", exact=True).click()
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, offline_result(), 1)
    expect(page.locator("#login-status")).to_contain_text("saved_device_login (-100)")
    page.evaluate("""window.loginStartResult = {
        state:'awaiting_scan', qr_available:true, qr_generation:1
    }""")
    page.locator("#login-retry").click()
    expect(page.locator("#login-qr")).to_be_visible()
    expect(page.locator("#login-status")).to_have_text("请使用手机微信扫码登录。")


def test_qr_generation_replaced_and_visibility_resumes_same_operation(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-qr")).to_be_visible()
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable:true, value:true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    before = len(page.evaluate("window.calls"))
    page.wait_for_timeout(2200)
    assert len(page.evaluate("window.calls")) == before
    page.evaluate("""() => {
        window.loginStatusResult = {state:'awaiting_scan',qr_available:true,qr_generation:2};
        Object.defineProperty(document, 'hidden', {configurable:true, value:false});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    page.wait_for_function("""window.calls.some(
        c => c[0] === 'connection/login/qr' && c[1].generation === 2
    )""")
    assert len(page.evaluate("window.calls.filter(c => c[0] === 'connection/login/start')")) == 1


def test_bot_switch_discards_late_qr_response(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("window.deferQr = true")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    page.wait_for_function("window.pendingQrs.length === 1")
    page.get_by_label("机器人").select_option("native-2")
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, offline_result(), 1)
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    page.wait_for_function("window.pendingQrs.length === 2")
    page.evaluate("window.pendingQrs[0]({image:'data:image/png;base64,OLDQR',generation:1})")
    expect(page.locator("#login-qr")).to_be_hidden()
    page.evaluate("window.pendingQrs[1]({image:'data:image/png;base64,NEWQR',generation:1})")
    expect(page.locator("#login-qr")).to_have_attribute("src", "data:image/png;base64,NEWQR")
    assert "OLDQR" not in page.content()


def test_switching_back_to_expired_bot_keeps_manual_retry_visible(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("window.loginStartResult = {state:'expired',qr_available:false}")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-retry")).to_be_visible()
    page.get_by_label("机器人").select_option("native-2")
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": True,
            "health": "online",
            "auth_state": "authenticated",
        },
        1,
    )
    page.get_by_label("机器人").select_option("native-1")
    page.wait_for_function("window.pendingChecks.length === 3")
    complete(page, offline_result(), 2)
    expect(page.locator("#login-retry")).to_be_visible()
    expect(page.locator("#login-status")).to_contain_text("过期")


def test_late_qr_cannot_reappear_after_account_becomes_online(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("window.deferQr = true")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    page.wait_for_function("window.pendingQrs.length === 1")
    page.get_by_role("button", name="刷新", exact=True).click()
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": True,
            "health": "online",
            "auth_state": "authenticated",
        },
        1,
    )
    expect(page.locator("#login-panel")).to_be_hidden()
    page.evaluate("window.pendingQrs[0]({image:'data:image/png;base64,LATEQR',generation:1})")
    page.wait_for_timeout(100)
    assert not page.locator("#login-qr").get_attribute("src")


@pytest.mark.parametrize(
    "result",
    [
        {
            "state": "connected",
            "wechat_online": False,
            "health": "offline",
            "auth_state": "authenticated",
        },
        {
            "state": "failed",
            "wechat_online": None,
            "health": "unavailable",
            "auth_state": "unknown",
        },
    ],
)
def test_ineligible_health_never_starts_login(page, result):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, result)
    expect(page.get_by_role("button", name="刷新", exact=True)).to_be_enabled()
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.evaluate("window.calls.some(c => c[0].startsWith('connection/login/'))")


def test_login_authorization_failure_has_safe_manual_retry(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
        window.AstrBotPluginView.apiPost = () =>
            Promise.reject(new Error('SENSITIVE TOKEN RAW ERROR'));
    }""")
    start_check(page)
    complete(page, offline_result())
    expect(page.locator("#login-status")).to_contain_text("管理员权限")
    expect(page.locator("#login-retry")).to_be_visible()
    expect(page.locator("body")).not_to_contain_text("SENSITIVE")


@pytest.mark.parametrize("reason", ["微信账号尚未登录", "微信账号当前不在线"])
def test_native_connected_and_wechat_offline_are_shown_separately(page, reason):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": False, "reason": reason})
    expect(page.locator("#connection-status")).to_have_text("已连接")
    expect(page.locator("#connection-status")).to_have_css("color", "rgb(37, 99, 235)")
    expect(page.locator("#wechat-status")).to_have_text("离线")
    expect(page.locator("#failure-reason")).to_be_visible()
    expect(page.locator("#failure-reason")).to_have_text(reason)
    expect(page.locator(".connection-reason")).to_have_css("border-left-width", "1px")
    expect(page.get_by_role("button", name="刷新")).to_be_enabled()


def panel_result():
    from datetime import date, timedelta

    days = [
        {
            "date": (date.today() - timedelta(days=i)).isoformat(),
            "received": 12 - i,
            "replied": 6 - i,
            "failed": 1,
            "partial": 0,
        }
        for i in reversed(range(7))
    ]
    return {
        "statistics": {
            "available": True,
            "days": days,
            "today": days[-1],
            "summary": {
                **{key: sum(day[key] for day in days) for key in ("received", "replied", "failed")},
                "pending_review": 2,
            },
            "pending_review": 2,
            "since": days[0]["date"] + "T12:00:00+08:00",
            "timezone": "CST",
        },
        "config": {
            "enable_private_reply": True,
            "group_reply_mode": "mention",
            "enable_media": True,
            "allowed_users": 3,
            "allowed_groups": 0,
        },
    }


def test_compact_panel_chart_config_and_mobile_dark_mode(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", panel_result())
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    expect(page.locator("#metric-received")).to_have_text("63")
    expect(page.locator("#metric-replied")).to_have_text("21")
    expect(page.locator("#metric-health-badge")).to_have_text("2 待核对 · 7 失败")
    expect(page.locator("#panel-note")).to_be_hidden()
    expect(page.locator("#daily-chart [data-day]")).to_have_count(7)
    last = page.locator("#daily-chart [data-day]").last
    last.focus()
    expect(page.locator("#chart-detail")).to_contain_text("接收 12")
    expect(page.locator("#chart-detail")).to_contain_text("已回复 6")
    expect(page.locator("#config-content")).to_be_hidden()
    page.get_by_text("配置概览", exact=True).click()
    expect(page.locator("#config-content")).to_contain_text("仅 @回复")
    expect(page.locator("#config-content")).to_contain_text("3 人")
    for width in (320, 420, 900):
        page.set_viewport_size({"width": width, "height": 720})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    expect(page.locator("body")).to_have_css("background-color", "rgb(11, 17, 32)")


def test_statistics_failure_clears_previous_bot_and_keeps_connection(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("value => window.panelResult = value", panel_result())
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    expect(page.locator("#metric-received")).to_have_text("63")
    page.evaluate("window.panelError = true")
    page.get_by_label("机器人").select_option("native-2")
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, {"state": "connected", "wechat_online": True}, 1)
    expect(page.locator("#metric-received")).to_have_text("—")
    expect(page.locator("#panel-note")).to_contain_text("统计请求失败")
    expect(page.locator("#daily-chart [data-day]")).to_have_count(0)
    expect(page.locator("#connection-status")).to_have_text("已连接")
    expect(page.locator("body")).not_to_contain_text("PRIVATE DETAILS")


def test_zero_counts_and_uncollected_days_are_distinct(page):
    open_view(page, [{"id": "native-1"}])
    result = panel_result()
    for day in result["statistics"]["days"]:
        day.update(received=None, replied=None, failed=None, partial=None)
    result["statistics"]["days"][-1].update(received=0, replied=0, failed=0, partial=0)
    result["statistics"]["summary"].update(received=0, replied=0, failed=0)
    page.evaluate("value => window.panelResult = value", result)
    start_check(page)
    complete(page, {"state": "failed", "wechat_online": None, "reason": "服务不可达"})
    expect(page.locator("#metric-received")).to_have_text("0")
    expect(page.locator("#daily-chart [data-day]")).to_have_count(7)
    page.locator("#daily-chart [data-day]").first.focus()
    expect(page.locator("#chart-detail")).to_contain_text("未采集")
    page.locator("#daily-chart [data-day]").last.focus()
    expect(page.locator("#chart-detail")).to_contain_text("接收 0")
    expect(page.locator("#connection-status")).to_have_text("连接失败")


def test_unreadable_statistics_has_an_explicit_error_state(page):
    open_view(page, [{"id": "native-1"}])
    message = "无法读取统计，请检查机器人状态库是否可用"
    page.evaluate(
        "message => window.panelResult = {statistics: {available: false, reason: message}}",
        message,
    )
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    expect(page.locator("#panel-note")).to_have_text(message)
    expect(page.locator("#metric-received")).to_have_text("—")


def test_automatic_refresh_is_non_overlapping_and_pauses_when_hidden(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", panel_result())
    start_check(page)
    page.clock.fast_forward(31000)
    assert page.evaluate("window.pendingChecks.length") == 1
    complete(page, {"state": "connected", "wechat_online": True})
    expect(page.get_by_role("button", name="刷新")).to_be_enabled()
    last_day = page.locator("#daily-chart [data-day]").last
    last_day.focus()
    focused_day = last_day.get_attribute("data-day")
    page.clock.fast_forward(30000)
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, {"state": "connected", "wechat_online": True}, 1)
    expect(page.get_by_role("button", name="刷新")).to_be_enabled()
    expect(page.locator("#panel-toast")).to_be_hidden()
    expect(page.locator(f'#daily-chart [data-day="{focused_day}"]')).to_be_focused()
    page.evaluate("Object.defineProperty(document, 'hidden', {get: () => true})")
    page.clock.fast_forward(60000)
    assert page.evaluate("window.pendingChecks.length") == 2


@pytest.mark.parametrize(
    "result",
    [
        offline_result(),
        {"state": "failed", "wechat_online": None, "reason": "Native 服务不可达"},
    ],
)
def test_automatic_refresh_preserves_offline_status_and_layout(page, result):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, result)
    expect(page.get_by_role("button", name="刷新", exact=True)).to_be_enabled()
    if result.get("health") == "offline":
        page.get_by_text("重新登录", exact=True).click(timeout=3000)
        expect(page.locator("#login-qr")).to_be_visible()
        notice = page.locator("#login-panel")
        expect(page.locator("#failure-reason")).to_be_hidden()
    else:
        notice = page.locator("#failure-reason")
        expect(notice).to_have_text(result["reason"])
    connection_status = page.locator("#connection-status").inner_text()
    wechat_status = page.locator("#wechat-status").inner_text()
    active_content = notice if result.get("health") == "offline" else page.locator(".metrics")
    metrics_top = active_content.bounding_box()["y"]

    for index in (1, 2):
        page.clock.fast_forward(30000)
        page.wait_for_function(f"window.pendingChecks.length === {index + 1}")
        expect(page.locator("#connection-status")).to_have_text(connection_status)
        expect(page.locator("#wechat-status")).to_have_text(wechat_status)
        expect(notice).to_be_visible()
        assert active_content.bounding_box()["y"] == metrics_top
        complete(page, result, index)
        expect(page.get_by_role("button", name="刷新", exact=True)).to_be_enabled()
        assert active_content.bounding_box()["y"] == metrics_top

    page.get_by_role("button", name="刷新", exact=True).click()
    page.wait_for_function("window.pendingChecks.length === 4")
    expect(page.locator("#connection-status")).to_have_text("检测中")
    complete(page, {"state": "connected", "wechat_online": True, "health": "online"}, 3)
    expect(page.locator("#connection-status")).to_have_text("已连接")
    expect(page.locator("#wechat-status")).to_have_text("在线")
    expect(page.locator("#failure-reason")).to_be_hidden()
    expect(page.locator("#login-panel")).to_be_hidden()


def test_post_login_checks_preserve_offline_status_until_online(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("window.loginStartResult = {state:'succeeded', qr_available:false}")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-status")).to_contain_text("登录任务已完成")
    expect(page.get_by_role("button", name="刷新", exact=True)).to_be_enabled()
    login_top = page.locator("#login-panel").bounding_box()["y"]

    for index in (1, 2):
        page.clock.fast_forward(2000)
        page.wait_for_function(f"window.pendingChecks.length === {index + 1}")
        expect(page.locator("#connection-status")).to_have_text("已连接")
        expect(page.locator("#wechat-status")).to_have_text("离线")
        expect(page.locator("#failure-reason")).to_be_hidden()
        expect(page.locator("#login-status")).to_contain_text("登录任务已完成")
        assert page.locator("#login-panel").bounding_box()["y"] == login_top
        complete(page, offline_result(), index)
        expect(page.get_by_role("button", name="刷新", exact=True)).to_be_enabled()

    page.clock.fast_forward(2000)
    page.wait_for_function("window.pendingChecks.length === 4")
    complete(page, {"state": "connected", "wechat_online": True, "health": "online"}, 3)
    expect(page.locator("#wechat-status")).to_have_text("在线")
    expect(page.locator("#failure-reason")).to_be_hidden()
    expect(page.locator("#login-panel")).to_be_hidden()


def rich_panel_result():
    import time

    base = panel_result()
    now = time.time()
    base["statistics"]["summary"] = {
        "received": 195,
        "replied": 62,
        "failed": 0,
        "partial": 0,
        "pending_review": 1,
        "group_received": 165,
        "private_received": 30,
        "group_replied": 34,
        "private_replied": 28,
        "active_threads": 3,
        "active_groups": 2,
        "active_privates": 1,
    }
    base["statistics"]["threads"] = [
        {
            "thread": "g1@chatroom",
            "kind": "group",
            "name": "产品群 <script>alert(1)</script>",
            "short_id": "g1@chatroom",
            "whitelisted": True,
            "received": 120,
            "admitted": 40,
            "replied": 20,
            "failed": 0,
            "partial": 0,
            "pending_review": 0,
            "last_active_at": now - 120,
            "last_active_day": base["statistics"]["days"][-1]["date"],
            "spark": [10, 15, 20, 18, 12, 22, 23],
            "tokens": 6000,
            "calls": 8,
            "sessions": [],
        },
        {
            "thread": "g2@chatroom",
            "kind": "group",
            "name": "内测交流群",
            "short_id": "g2@chatroom",
            "whitelisted": False,
            "received": 45,
            "admitted": 20,
            "replied": 14,
            "failed": 0,
            "partial": 0,
            "pending_review": 1,
            "last_active_at": now - 600,
            "last_active_day": base["statistics"]["days"][-1]["date"],
            "spark": [5, 6, 7, 6, 7, 7, 7],
            "tokens": 16000,
            "calls": 18,
            "sessions": [
                {"label": "林工", "short_id": "wxid_lin", "tokens": 10000, "calls": 10},
                {"label": "陈同学", "short_id": "wxid_chen", "tokens": 6000, "calls": 8},
            ],
        },
        {
            "thread": "wxid_alice",
            "kind": "private",
            "name": "Alice",
            "short_id": "wxid_alice",
            "whitelisted": True,
            "received": 30,
            "admitted": 30,
            "replied": 28,
            "failed": 0,
            "partial": 0,
            "pending_review": 0,
            "last_active_at": now - 1800,
            "last_active_day": base["statistics"]["days"][-1]["date"],
            "spark": [4, 4, 4, 5, 3, 5, 5],
            "tokens": 3400,
            "calls": 12,
            "sessions": [],
        },
    ]
    base["tokens"] = {
        "available": True,
        "range_days": 7,
        "total_tokens": 25400,
        "input_other": 12000,
        "input_cached": 8000,
        "input_tokens": 20000,
        "output_tokens": 5400,
        "calls": 38,
        "unknown_usage_calls": 0,
        "cache_hit_rate": 0.4,
        "by_scene": {
            "group": {"tokens": 22000, "calls": 26},
            "private": {"tokens": 3400, "calls": 12},
        },
        "by_plugin": [
            {
                "plugin_id": "__agent__",
                "label": "主对话 Agent",
                "tokens": 18000,
                "calls": 28,
                "group_tokens": 14600,
                "private_tokens": 3400,
                "group_calls": 16,
                "private_calls": 12,
            },
            {
                "plugin_id": "astrbot_plugin_wechat_native",
                "label": "WeChat Native 内置能力",
                "tokens": 7400,
                "calls": 10,
                "group_tokens": 7400,
                "private_tokens": 0,
                "group_calls": 10,
                "private_calls": 0,
            },
        ],
    }
    return base


def test_scheme_a_threads_tokens_plugins_filters_and_xss_safety(page):
    page.set_viewport_size({"width": 1280, "height": 900})
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", rich_panel_result())
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})

    expect(page.locator("#metric-active-threads")).to_have_text("3")
    expect(page.locator("#metric-received")).to_have_text("195")
    expect(page.locator("#metric-replied")).to_have_text("62")
    expect(page.locator("#metric-tokens")).to_have_text("25.4K")
    expect(page.locator("#metric-cache-badge")).to_have_text("缓存 40%")
    expect(page.locator("#threads-body tr")).to_have_count(3)
    expect(page.locator("#threads-body tr").first).to_contain_text("<script>alert(1)</script>")
    assert page.locator("#threads-body script").count() == 0

    # Filter group / private / all
    page.locator('#thread-filters [data-filter="private"]').click()
    expect(page.locator("#threads-body tr")).to_have_count(1)
    expect(page.locator("#threads-body")).to_contain_text("Alice")

    page.locator('#thread-filters [data-filter="group"]').click()
    expect(page.locator("#threads-body tr")).to_have_count(2)

    # Sort by tokens -> g2 (16k) appears first
    page.locator('#thread-sorts [data-sort="tokens"]').click()
    expect(page.locator("#threads-body tr").first).to_contain_text("内测交流群")

    # Expand UMO sub-sessions
    page.get_by_role("button", name="2 独立会话").click()
    expect(page.locator("#threads-body .sub-session-row")).to_contain_text("林工 · 10k (10 次)")

    # Privacy mask toggle
    page.locator("#toggle-privacy").click()
    expect(page.locator("#threads-body")).not_to_contain_text("内测交流群")
    expect(page.locator("#threads-body")).not_to_contain_text("林工")
    page.locator("#toggle-privacy").click()
    expect(page.locator("#threads-body")).to_contain_text("内测交流群")

    # Plugin vs scene breakdown toggle
    expect(page.locator("#breakdown-list")).to_contain_text("主对话 Agent")
    page.locator('#breakdown-tabs [data-breakdown="scene"]').click()
    expect(page.locator("#breakdown-list")).to_contain_text("群聊场景")
    expect(page.locator("#breakdown-list")).to_contain_text("22k")

    chat = page.locator("#threads-body tr").filter(has_text="产品群")
    received = chat.get_by_text("120 条", exact=True)
    replied = chat.get_by_text("20 回复", exact=True)
    rate = chat.get_by_text("16.7%", exact=True)
    for width in (320, 420, 600, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        expect(received).to_be_visible()
        expect(replied).to_be_visible()
        expect(rate).to_be_visible()
        assert received.bounding_box()["y"] == replied.bounding_box()["y"]
        assert rate.bounding_box()["y"] > replied.bounding_box()["y"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_monthly_thread_token_bars_show_compact_daily_usage_on_hover(page):
    page.set_viewport_size({"width": 1280, "height": 900})
    result = rich_panel_result()
    stats = result["statistics"]
    stats["today"]["date"] = "2026-12-27"
    stats["month_token_dates"] = [f"2026-12-{day:02d}" for day in range(1, 32)]
    stats["threads"][0]["monthly_tokens"] = {"2026-12-01": 1200, "2026-12-27": 4800}
    result["tokens"]["total_tokens"] = 1_240_321
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", result)
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})

    card = page.locator("#metric-tokens")
    expect(card).to_have_text("1.2M")
    expect(card).to_have_attribute("title", "1,240,321 Token")
    expect(page.get_by_role("columnheader", name="本月每日 Token")).to_be_visible()
    chat = page.get_by_role("row").filter(has_text="产品群")
    chart = chat.get_by_role("group", name="本月每日 Token 消耗")
    expect(chart.locator("[data-day]")).to_have_count(27)
    chart.locator('[data-day="2026-12-01"]').hover()
    expect(chart.get_by_role("status")).to_have_text("12/01 · 1.2K")
    chart.locator('[data-day="2026-12-02"]').hover()
    expect(chart.get_by_role("status")).to_have_text("12/02 · 0")
    chart.focus()
    chart.press("ArrowRight")
    expect(chart.get_by_role("status")).to_have_text("12/03 · 0")


def test_switching_usage_periods_displays_compact_tokens_and_ignores_old_responses(page):
    month = rich_panel_result()
    today = rich_panel_result()
    today["tokens"]["total_tokens"] = 1234
    open_view(page, [{"id": "native-1"}])
    page.evaluate("value => window.panelResult = value", month)
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    picker = page.get_by_role("group", name="统计时间范围")
    today_button = picker.get_by_role("button", name="今日")
    month_button = picker.get_by_role("button", name="本月")
    expect(picker.get_by_role("button")).to_have_count(2)
    expect(month_button).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#metric-tokens")).to_have_text("25.4K")

    page.evaluate("value => window.panelResult = value", today)
    today_button.click()
    expect(today_button).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#metric-tokens")).to_have_text("1.2K")
    expect(page.locator("#daily-chart [data-day]")).to_have_count(7)

    page.evaluate("window.deferPanel = true")
    month_button.click()
    expect(page.locator("#metric-tokens")).to_have_text("—")
    today_button.click()
    page.wait_for_function("window.pendingPanels.length === 2")
    assert page.evaluate("window.calls.filter(c => c[0] === 'connection/panel').slice(-2)") == [
        ["connection/panel", {"bot_id": "native-1", "period": "month"}],
        ["connection/panel", {"bot_id": "native-1", "period": "today"}],
    ]
    page.evaluate("value => window.pendingPanels[1](value)", today)
    expect(page.locator("#metric-tokens")).to_have_text("1.2K")
    page.evaluate("value => window.pendingPanels[0](value)", month)
    expect(page.locator("#metric-tokens")).to_have_text("1.2K")


def test_qr_login_shows_progress_in_a_single_card(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-step-1")).to_have_attribute("aria-current", "step")
    expect(page.locator("#login-qr")).to_be_visible()
    expect(page.locator("#failure-reason")).to_be_hidden()
    expect(page.locator("#login-panel")).to_have_css("border-left-width", "1px")
    for width in (320, 375, 900, 1280):
        page.set_viewport_size({"width": width, "height": 640})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("window.loginStatusResult = {state:'awaiting_approval', qr_available:false}")
    expect(page.locator("#login-step-2")).to_have_attribute("aria-current", "step", timeout=4000)
    expect(page.locator("#login-step-1")).not_to_have_attribute("aria-current", "step")
    expect(page.locator("#login-qr")).to_be_hidden()


def test_profile_tabs_and_private_edit(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      const original = window.AstrBotPluginView.apiPost;
      const profile = {nickname:"小橘", username:"wxid_1", gender:"male", region:{},
          signature:"你好", patSuffix:"", accountId:"a", cover:{available:false}};
      window.AstrBotPluginView.apiPost = async (endpoint,args) => {
        if (endpoint !== "connection/profile") return original(endpoint,args);
        window.calls.push([endpoint,args]);
        if(args.action === "patch") { Object.assign(profile,args.fields); return {ok:true}; }
        return {profile,revision:"rev", editable:true,pending:true,mode:"read",version:"4.10.0"};
      };
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-qr")).to_be_visible()
    page.get_by_text("数据概览", exact=True).click(timeout=1500)
    expect(page.locator("#login-qr")).to_be_hidden()
    page.get_by_text("前往登录").click()
    expect(page.locator("#login-qr")).to_be_visible()
    page.locator("#test-connection").click()
    page.wait_for_function("window.pendingChecks.length===2")
    complete(page, dict(health="online", state="connected", wechat_online=True), 1)
    expect(page.locator("#profile-name")).to_have_text("小橘")
    expect(page.locator("#profile-fields .profile-line").first).to_have_css("font-size", "12px")
    expect(page.locator("#profile-notice")).to_be_empty(timeout=500)
    expect(page.locator("#profile-review")).to_have_count(0)
    page.get_by_role("button", name="编辑个人资料").click()
    expect(page.locator("#profile-fields")).not_to_contain_text("地区", timeout=500)
    for label in ("国家或地区", "省份", "城市"):
        expect(page.get_by_label(label, exact=True)).to_have_count(0)
    page.get_by_label("昵称", exact=True).fill("小北")
    page.get_by_text("保存修改").click()
    expect(page.locator("#profile-name")).to_have_text("小北")
    expect(page.locator("#panel-toast")).to_have_text("保存成功")
    fields = page.evaluate("window.calls.find(c=>c[1].action==='patch')[1].fields")
    assert fields == {"nickname": "小北"}
    for width in (320, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.locator("#robot-select").select_option("native-2")
    expect(page.locator("#profile-name")).to_be_hidden()


def test_profile_media_and_reset_confirmation(page):
    from test_native_client import VALID_PNG

    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const profile = {nickname:"小橘", avatarAvailable:true, accountId:"a", cover:{}};
      window.AstrBotPluginView.apiPost = async (endpoint,args) => {
        window.calls.push([endpoint,args]);
        if (args.action==="qr-code" || args.action==="reset") {
          return {image:"data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"};
        }
        if (args.action==="avatar") return {image:document.createElement("canvas").toDataURL()};
        if (args.action==="upload") return {ok:true};
        if (args.action==="signal") return {signal:1};
        return {profile,revision:"rev",editable:true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    expect(page.locator("#profile-avatar img")).to_be_visible()
    for width in (1280, 320, 420):
        page.set_viewport_size({"width": width, "height": 640})
        qr = page.locator("#personal-qr").bounding_box()
        logout = page.locator("#logout-account").bounding_box()
        assert qr["y"] == logout["y"] and qr["x"] + qr["width"] < logout["x"]
        assert logout["x"] + logout["width"] <= width
    page.locator("#profile-avatar").click()
    expect(page.locator("#profile-dialog img")).to_be_visible()
    page.get_by_role("button", name="更换头像", exact=True).click()
    page.locator("input[type=file]").set_input_files(
        {"name": "avatar.png", "mimeType": "image/png", "buffer": VALID_PNG}
    )
    page.get_by_text("确认更换").click(timeout=2500)
    expect(page.locator("#profile-dialog")).to_be_hidden()
    assert page.evaluate("window.calls.find(c=>c[1].action==='upload')[1].kind") == "avatar"
    page.locator("#personal-qr").click()
    page.get_by_text("重置二维码", exact=True).click()
    assert not page.evaluate("window.calls.some(c=>c[1].action==='reset')")
    page.get_by_text("确认重置").click()
    expect(page.get_by_text("保存二维码")).to_be_visible()
    assert page.evaluate("window.calls.filter(c=>c[1].action==='reset').length") == 1
    page.keyboard.press("Escape")
    expect(page.locator("#profile-dialog img")).to_have_count(0)


def test_saved_location_card(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const locations = {revision:"places1",items:[],enabled:true};
      window.AstrBotPluginView.apiPost=async (_,args)=>{
        if (args.action==="save_location" || args.action==="delete_location") {
          if (args.revision!==locations.revision) return {reason:"stale"};
          locations.items=args.item?[{...args.item,id:"p1"}]:[];
          locations.revision+="x";
          return {ok:true};
        }
        return {profile:{nickname:"昵称",gender:"male",region:{},cover:{}},
                locations,revision:"profile",editable:false,contactScope:"first"};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    page.get_by_role("button", name="添加位置").click(timeout=2500)
    dialog = page.locator("#profile-dialog")
    values = {"位置名称": '<b id="injected">门店</b>', "详细地址": '新街 1 号 "A"',
              "位置标签": "公司, <i>店铺</i>", "纬度": "0", "经度": "120.5"}
    for label, value in values.items():
        dialog.get_by_label(label, exact=True).fill(value)
    assert not dialog.get_by_label("允许 AI 发送").is_checked()
    dialog.get_by_label("允许 AI 发送").check()
    dialog.get_by_label("设为默认").check()
    dialog.get_by_label("坐标系", exact=True).select_option("wgs84")
    dialog.get_by_role("button", name="保存位置").click()
    card = page.locator("#saved-locations")
    expect(card).to_contain_text(values["位置名称"])
    expect(card).to_contain_text("<i>店铺</i>")
    assert not card.locator("#injected,i").count()
    card.get_by_role("button", name="编辑").click()
    for label, value in values.items():
        expect(dialog.get_by_label(label, exact=True)).to_have_value(value)
    expect(dialog.get_by_label("坐标系", exact=True)).to_have_value("wgs84")
    expect(dialog.get_by_label("设为默认")).to_be_checked()
    dialog.get_by_label("位置名称", exact=True).fill("新门店")
    dialog.get_by_role("button", name="保存位置").click()
    expect(card).to_contain_text("新门店")
    page.click('[data-account-tab="contacts"]')
    expect(card).not_to_be_visible()
    page.click('[data-account-tab="profile"]')
    expect(card).to_contain_text("新门店")
    page.set_viewport_size({"width": 375, "height": 780})
    card.get_by_role("button", name="删除").click()
    expect(dialog).to_contain_text("新门店")
    dialog.get_by_role("button", name="取消").click()
    expect(card).to_contain_text("新门店")
    card.get_by_role("button", name="删除").click()
    dialog.get_by_role("button", name="确认删除").click()
    expect(card).to_contain_text("暂无常用位置")


def test_remote_profile_signal_preserves_draft(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      window.version=1;
      window.AstrBotPluginView.apiPost=async (_,args)=>args.action==="signal"
        ? {signal:window.version}
        : {profile:{nickname:"昵称"+window.version,gender:"male",region:{},cover:{}},
           revision:String(window.version),editable:true,mode:"disabled"};
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    expect(page.locator("#profile-name")).to_have_text("昵称1")
    page.evaluate("window.version=2")
    page.clock.fast_forward(3000)
    expect(page.locator("#profile-name")).to_have_text("昵称2")
    page.locator("#edit-profile").click()
    page.get_by_label("昵称", exact=True).fill("草稿")
    page.evaluate("window.version=3")
    page.clock.fast_forward(3000)
    expect(page.locator("#panel-toast")).to_contain_text("资料已变化")
    expect(page.get_by_label("昵称", exact=True)).to_have_value("草稿")
    expect(page.get_by_text("保存修改")).to_be_disabled(timeout=500)
    page.keyboard.press("Escape")
    expect(page.locator("#profile-dialog")).to_be_hidden(timeout=500)
    expect(page.locator("#profile-name")).to_have_text("昵称3")


def test_avatar_refresh_does_not_block_profile_save(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      window.version = 1;
      window.AstrBotPluginView.apiPost = async (_, args) => {
        if (args.action === "signal") return {signal: window.version};
        if (args.action === "patch") { window.patch = args; return {ok:true}; }
        return {profile:{nickname:"小橘", gender:"male", region:{}, cover:{},
                         avatarRevision:String(window.version)},
                revision:String(window.version), editRevision:"text1", editable:true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    page.locator("#edit-profile").click()
    page.get_by_label("昵称", exact=True).fill("小北")
    save = page.get_by_text("保存修改")
    expect(save).to_be_enabled()
    page.evaluate("window.version=2")
    page.clock.fast_forward(3000)
    expect(page.locator("#panel-toast")).to_be_hidden(timeout=500)
    expect(save).to_be_enabled(timeout=500)
    save.click()
    assert page.evaluate("window.patch.revision") == "text1"
    assert page.evaluate("window.patch.fields") == {"nickname": "小北"}


def test_profile_icons_copy_and_sync_toast(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      Object.defineProperty(navigator, "clipboard", {value:{
        writeText: async () => {throw new Error("blocked")}
      }});
      document.execCommand = command => {
        if (command !== "copy") return false;
        window.copied = window.getSelection().toString();
        return true;
      };
      window.AstrBotPluginView.apiPost = async (_,args) => {
        if (args.action === "sync") return new Promise(resolve => window.finishSync = resolve);
        return {profile:{nickname:"小橘",alias:"orange",gender:"male",region:{},cover:{}},
                revision:"rev",editable:true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    expect(page.locator("#profile-info .profile-line")).to_have_count(4, timeout=700)
    for label in ("管理权限", "私聊管理", "上次同步"):
        expect(page.locator("#profile-info")).not_to_contain_text(label)
    copy = page.get_by_role("button", name="复制微信号")
    expect(copy.locator("svg")).to_be_visible(timeout=1000)
    expect(page.locator("#edit-profile svg")).to_be_visible()
    expect(page.locator("#change-avatar")).to_have_count(0)
    for width in (320, 1180):
        page.set_viewport_size({"width": width, "height": 800})
        expect(page.locator("#profile-avatar")).to_be_visible()
        card = page.locator(".profile-card:has(#profile-fields):has(#profile-info)")
        expect(card).to_have_count(1, timeout=1000)
        tabs = page.locator("#account-tabs").bounding_box()
        personal = page.locator("#personal-pane")
        assert personal.bounding_box()["y"] == tabs["y"] + tabs["height"]
        expect(personal).to_have_css("border-radius", "0px")
        fields = card.locator("#profile-fields").bounding_box()
        info = card.locator("#profile-info").bounding_box()
        assert fields["y"] + fields["height"] <= info["y"]
        assert fields["x"] == info["x"] and fields["width"] == info["width"]
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    copy.click()
    assert page.evaluate("window.copied") == "orange"
    toast = page.locator("#panel-toast")
    expect(toast).to_contain_text("已复制")
    expect(copy).to_have_text("")
    page.evaluate("document.execCommand = () => false")
    copy.click()
    expect(toast).to_contain_text("已选中内容")
    assert page.evaluate("window.getSelection().toString()") == "orange"
    expect(copy.locator("svg")).to_be_visible()
    page.evaluate("navigator.clipboard.writeText = async text => { window.copied = text; }")
    page.get_by_role("button", name="复制机器人 ID").click()
    assert page.evaluate("window.copied") == "native-1"
    expect(toast).to_contain_text("已复制")
    sync = page.locator(".profile-account-actions").get_by_role("button", name="从微信同步资料")
    expect(sync.locator("svg")).to_be_visible(timeout=1000)
    expect(sync).to_have_text("")
    sync.click()
    expect(sync).to_be_disabled()
    expect(toast).to_contain_text("正在同步")
    expect(page.locator("#profile-notice")).to_be_empty()
    page.evaluate("window.finishSync({profile:{nickname:'小北'},revision:'2',editable:true})")
    expect(toast).to_contain_text("同步成功")
    expect(page.locator("#profile-name")).to_have_text("小北")
    expect(page.locator("#profile-notice")).to_be_empty()
    page.clock.fast_forward(4000)
    expect(toast).to_be_hidden()
    page.locator("#sync-profile").click()
    page.evaluate("window.finishSync({reason:'同步失败'})")
    expect(toast).to_contain_text("同步失败")
    expect(page.locator("#profile-name")).to_have_text("小北")


def test_profile_save_error_toast_and_direct_close(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      window.AstrBotPluginView.apiPost = async (_,args) => {
        if (args.action === "patch") return {reason:"微信未保存修改，请检查填写内容。"};
        if (args.action === "signal") return {signal:1};
        return {profile:{nickname:"小橘",gender:"male",region:{},cover:{}},
                revision:"rev",editable:true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    page.locator("#edit-profile").click()
    signature = page.get_by_label("个性签名", exact=True)
    signature.fill("新签名")
    page.get_by_text("保存修改").click()
    toast = page.locator("#panel-toast")
    expect(toast).to_contain_text("微信未保存修改", timeout=500)
    expect(toast).to_be_in_viewport()
    expect(signature).to_have_value("新签名")
    page.clock.fast_forward(4000)
    expect(toast).to_be_hidden()
    page.get_by_role("button", name="取消").click()
    expect(page.locator("#profile-dialog")).to_be_hidden()
    page.locator("#edit-profile").click()
    expect(signature).to_have_value("")
    signature.fill("另一条签名")
    page.locator("#close-profile").click()
    expect(page.locator("#profile-dialog")).to_be_hidden()


def test_generated_signature_saves_from_profile_only(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      const profile = {nickname:"小橘",gender:"male",signature:"原签名",cover:{}};
      window.AstrBotPluginView.apiPost = async (_, args) => {
        window.calls.push(["profile", args]);
        if (args.action === "signature") return new Promise(resolve => window.finish = resolve);
        if (args.action === "patch") { Object.assign(profile,args.fields); return {ok:true}; }
        if (args.action === "signal") return {signal:1};
        return {profile, revision:"rev", editRevision:"text", editable:args.bot_id==="native-1"};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.locator("#account-tab").click()
    generate = page.locator("#profile-fields").get_by_role("button", name="AI 生成并保存签名")
    expect(generate.locator("svg")).to_be_visible(timeout=800)
    page.locator("#edit-profile").click()
    expect(page.locator("#profile-dialog button", has_text="生成")).to_have_count(0)
    field = page.get_by_label("个性签名", exact=True)
    field.fill("手动修改")
    page.get_by_text("保存修改").click()
    expect(page.locator("#profile-signature")).to_have_text("手动修改")
    page.evaluate("window.calls=[]")
    generate.click()
    expect(generate).to_be_disabled()
    assert page.evaluate("window.calls.at(-1)[1]") == {"bot_id": "native-1", "action": "signature"}
    page.evaluate("window.finish({signature:'清晨，街角有面包香。'})")
    expect(page.locator("#profile-signature")).to_have_text("清晨，街角有面包香。")
    expect(page.locator("#profile-fields")).to_contain_text("清晨，街角有面包香。")
    expect(page.locator("#profile-dialog")).to_be_hidden()
    patches = "window.calls.filter(c => c[1].action === 'patch').map(c => c[1])"
    assert page.evaluate(patches) == [
        {
            "action": "patch",
            "bot_id": "native-1",
            "revision": "text",
            "fields": {"signature": "清晨，街角有面包香。"},
        }
    ]
    generate.click()
    page.evaluate("window.finish({reason:'生成失败'})")
    expect(page.locator("#panel-toast")).to_have_text("生成失败")
    expect(page.locator("#profile-signature")).to_have_text("清晨，街角有面包香。")
    page.set_viewport_size({"width": 320, "height": 600})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    generate.click()
    page.locator("#robot-select").select_option("native-2")
    page.wait_for_function("window.pendingChecks.length === 2")
    complete(page, dict(health="online", state="connected", wechat_online=True), 1)
    expect(page.locator("#profile-name")).to_have_text("小橘")
    page.evaluate("window.finish({signature:'迟到的结果'})")
    expect(generate).to_have_count(0)
    assert len(page.evaluate(patches)) == 1


def test_group_management(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const group = {room:"r@chatroom",name:"开发群",role:"管理员",rule:"仅 @ 回复",
                     joined:true,notice:"旧公告",owner:"owner",saved:false};
      window.AstrBotPluginView.apiPost = async (path,args) => {
        if(path!=="connection/groups") throw Error();
        if(args.action==="list") return {scope:"s",items:[group]};
        if(args.action==="detail") return {group,revision:"v",editable:true};
        if(args.action==="members") return {items:[{uid:"u",name:"小明",role:"普通成员"}]};
        if(args.action==="settings") return {pin:false};
        window.calls.push([path,args]);
        group[args.action]=args.value;
        return {status:"accepted"};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.set_default_timeout(2000)
    page.locator("#groups-tab").click()
    expect(page.locator("#panel-toast")).to_be_hidden()
    page.get_by_role("button", name="刷新群列表").click()
    expect(page.locator("#panel-toast")).to_have_text("群列表已刷新", timeout=1000)
    page.locator("#groups-view .item").click()
    page.get_by_role("button", name="编辑群名称").click()
    page.locator("#group-value").fill("新群名")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(page.locator("#groups-view h2")).to_have_text("新群名")
    page.get_by_role("button", name="编辑群公告").click()
    page.locator("#group-value").fill("新公告")
    page.get_by_role("button", name="预览", exact=True).click()
    page.get_by_role("button", name="发布", exact=True).click()
    expect(page.locator("#groups-view .notice p")).to_have_text("新公告")
    page.get_by_role("button", name="群成员", exact=True).click()
    expect(page.locator("#groups-view .member")).to_contain_text("小明")
    page.get_by_role("button", name="群设置", exact=True).click()
    expect(page.get_by_role("switch", name="置顶聊天")).to_be_visible()
    page.locator("#overview-tab").click()
    expect(page.locator("#groups-view")).to_be_hidden()


def test_attachment_archive_preview(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      const chat=JSON.stringify({items:[{senderName:"Li",kind:"text",text:"<b>approved</b>"},
        {kind:"video"}]});
      const items=["mp4","json"].map((ext,i)=>({id:"a"+i,dir_id:"inbox",title:"Item "+i,
        filename:"a."+ext,ext,status:"active",aliases:[],source_kind:"chat",
        source_sender:"Alice",archive_type:i?"chat":null,sha256:"hash",byte_size:i?chat.length:4}));
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==="preview")return {ok:true,data:btoa(v.id==="a1"?chat:"demo")};
        return {ok:true,stats:{used:0,quota:1024,max:1024,logical:0},
          directories:[{id:"inbox",name:"待整理",visibility:"admin_only",targets:[]}],items};
      };
    }""")
    page.set_default_timeout(2500)
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator(".att-row").first.click()
    root.get_by_role("button", name="播放视频").click()
    root.locator("dialog video[controls][src]").wait_for()
    root.get_by_role("button", name="关闭", exact=True).click()
    root.get_by_role("button", name="返回列表").click()
    root.locator('[name="category"]').select_option("chat")
    assert root.locator(".att-row").count() == 1
    root.locator(".att-row").click()
    root.get_by_role("button", name="查看对话").click()
    root.get_by_text("<b>approved</b>", exact=True).wait_for()
    root.get_by_text("[视频]", exact=True).wait_for()
    assert not root.locator("dialog b").count()


def test_attachment_large_video_preview_guard(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      window.previewCalls=0;
      window.downloaded=null;
      const size=26*1024*1024;
      window.AstrBotPluginView.download=async (url,params,filename)=>{
        window.downloaded={url,params,filename};
      };
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==="preview"){window.previewCalls++;return {ok:false,reason:"stop"};}
        return {ok:true,stats:{used:size,quota:100*1024*1024,max:100*1024*1024,logical:size},
          directories:[{id:"inbox",name:"待整理",visibility:"admin_only",targets:[]}],
          items:[{id:"bigvid",dir_id:"inbox",title:"大视频",filename:"big.mp4",ext:"mp4",
            status:"active",aliases:[],source_kind:"chat",sha256:"hash",byte_size:size}]};
      };
    }""")
    page.set_default_timeout(2500)
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator(".att-row").click()
    root.get_by_role("button", name="播放视频").click()
    dlg = root.locator("dialog")
    expect(dlg).to_contain_text("该视频较大")
    assert page.evaluate("window.previewCalls") == 0
    dlg.get_by_role("button", name="下载原件").click()
    page.wait_for_function("window.downloaded?.filename==='big.mp4'")
    expect(page.locator("#panel-toast")).to_have_text("已发起下载", timeout=1000)
    assert page.evaluate("window.previewCalls") == 0
    dlg.get_by_role("button", name="仍要在线播放").click()
    page.wait_for_function("window.previewCalls===1")
    toast = page.locator("#panel-toast")
    expect(toast).to_be_visible()
    expect(toast).to_have_text("stop")
    expect(toast).to_have_attribute("data-state", "error")
    expect(toast).to_be_in_viewport()
    expect(root.locator(".af-note")).to_be_empty()
    expect(toast).to_be_hidden(timeout=5000)


def test_attachment_image_preview_after_move(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      const png="iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwC"+
        "AAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=";
      const items=[{id:"pic",dir_id:"pub",title:"照片",filename:"photo.png",ext:"png",
        status:"active",aliases:[],source_kind:"chat",sha256:"hash",byte_size:atob(png).length}];
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==="preview"){
          const response={ok:true,data:btoa(atob(png).slice(v.offset,v.offset+32))};
          return response.data ?? response; // AstrBot PluginViewFrame
        }
        return {ok:true,stats:{used:68,quota:1024,max:1024,logical:68},
          directories:[{id:"pub",name:"公开",visibility:"public",targets:[]}],items};
      };
    }""")
    page.set_default_timeout(2500)
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator(".att-row").click()
    root.get_by_role("button", name="查看图片").click()
    expect(root.locator("dialog")).not_to_contain_text("无法预览", timeout=500)
    page.wait_for_function("document.querySelector('dialog img')?.naturalWidth === 1")
    expect(page.locator("#panel-toast")).to_be_hidden()
    image = root.locator("dialog img")
    initial = image.bounding_box()
    x, y = initial["x"] + initial["width"] / 2, initial["y"] + initial["height"] / 2
    page.mouse.move(x, y)
    page.mouse.wheel(0, -120)
    page.wait_for_function(
        "w => document.querySelector('dialog img').getBoundingClientRect().width > w",
        arg=initial["width"],
        timeout=1000,
    )
    enlarged = image.bounding_box()
    page.mouse.down()
    page.mouse.move(x + 20, y)
    page.mouse.up()
    assert image.bounding_box()["x"] > enlarged["x"]
    page.mouse.wheel(0, 120)
    expect(root.get_by_role("button", name="100%")).to_be_visible()
    assert image.bounding_box() == initial
    page.mouse.wheel(0, -120)
    expect(root.get_by_role("button", name="100%")).to_be_hidden()
    page.keyboard.press("Escape")
    root.get_by_role("button", name="查看图片").click()
    expect(root.get_by_role("button", name="100%")).to_be_visible()
    assert image.bounding_box() == initial

    page.set_viewport_size({"width": 1280, "height": 820})
    initial = image.bounding_box()
    x = initial["x"] + initial["width"] * 0.65
    y = initial["y"] + initial["height"] / 2
    page.mouse.move(x, y)
    page.mouse.wheel(0, -120)
    expect(root.get_by_role("button", name="100%")).to_be_hidden()
    enlarged = image.bounding_box()
    assert abs(enlarged["x"] + enlarged["width"] * 0.65 - x) < 1
    page.mouse.dblclick(x, y)
    assert image.bounding_box() == initial
    root.get_by_role("button", name="放大图片").click()
    root.get_by_role("button", name="125%").click()
    assert image.bounding_box() == initial


def test_attachment_audio_preview(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      const items=[{id:"aud1",dir_id:"inbox",title:"客户语音",filename:"voice.wav",ext:"wav",
        status:"active",aliases:[],source_kind:"chat",source_sender:"Alice",
        sha256:"hash",byte_size:4}];
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==="preview")return {ok:true,data:btoa("demo")};
        return {ok:true,stats:{used:4,quota:1024,max:1024,logical:4},
          directories:[{id:"inbox",name:"待整理",visibility:"admin_only",targets:[]}],items};
      };
    }""")
    page.set_default_timeout(2500)
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator('[name="category"]').select_option("audio")
    assert root.locator(".att-row").count() == 1
    root.locator(".att-row").click()
    root.get_by_role("button", name="播放语音").click()
    root.locator("dialog audio[controls][src]").wait_for()
    root.get_by_role("button", name="关闭", exact=True).click()
    expect(root.locator("dialog")).to_have_count(0)


@pytest.mark.parametrize("chunk_size", [256, 768 * 1024])
def test_attachment_pdf_preview(page, chunk_size):
    import base64

    from test_pdf import make_pdf

    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    pdf = make_pdf([f"Page {i}" for i in range(20)])
    page.evaluate(
        """([encoded,chunkSize]) => {
          window.actions=[];
          const item={id:"pdf",dir_id:"inbox",title:"手册",filename:"guide.pdf",ext:"pdf",
            sha256:"hash",aliases:[],status:"active",byte_size:atob(encoded).length};
          window.AstrBotPluginView.apiPost=async (_,v)=>{
            actions.push(v.action);
            if(v.action==="preview")
              return {ok:true,data:btoa(atob(encoded).slice(v.offset,v.offset+chunkSize))};
            return {ok:true,stats:{used:3,quota:10240,max:1024,logical:3},
              directories:[{id:"inbox",name:"待整理",visibility:"admin_only",targets:[]}],
              items:[item]};
          };
          window.AstrBotPluginView.download=async (_,v)=>window.downloaded=v.attachment_id;
        }""",
        [base64.b64encode(pdf).decode(), chunk_size],
    )
    page.set_default_timeout(4000)
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator(".att-row").click()
    show = root.get_by_role("button", name="查看 PDF")
    show.click()
    dlg = root.locator("dialog[open]")
    canvas = dlg.locator("canvas")
    first = dlg.get_by_role("img", name="第 1 页，共 20 页", exact=True)
    expect(first).to_be_visible()
    expect(dlg.get_by_role("button")).to_have_count(2, timeout=500)
    expect(dlg.locator("input")).to_have_count(0)
    reads = page.evaluate("actions.filter(action=>action==='preview').length")
    assert reads == (len(pdf) + chunk_size - 1) // chunk_size
    pages = dlg.locator(".pdf-page")
    pages.evaluate("el=>el.scrollTop=el.scrollHeight")
    expect(dlg.get_by_role("img", name="第 20 页，共 20 页")).to_be_in_viewport()
    expect(first).to_have_count(0)
    pages.evaluate("el=>el.scrollTop=0")
    expect(first).to_be_in_viewport()
    assert page.evaluate("actions.filter(action=>action==='preview').length") == reads
    assert dlg.evaluate("el=>el.scrollWidth<=el.clientWidth")
    expect(dlg.get_by_text("生成描述草稿")).to_have_count(0)
    dlg.get_by_role("button", name="下载原件").click()
    assert page.evaluate("window.downloaded") == "pdf"
    page.keyboard.press("Escape")
    expect(dlg).to_have_count(0)
    show.click()
    expect(first).to_be_in_viewport()
    assert page.evaluate("!actions.includes('ai_draft')")
    page.keyboard.press("Escape")
    page.evaluate("""() => {
      window.AstrBotPluginView.apiPost=()=>new Promise(resolve=>window.latePdf=resolve);
    }""")
    show.click()
    page.wait_for_function("!!window.latePdf")
    page.keyboard.press("Escape")
    page.evaluate("""() => {
      window.latePdf({ok:true,data:btoa('bad')});
      window.AstrBotPluginView.apiPost=async ()=>({ok:false,reason:'原件已更换'});
    }""")
    show.click()
    expect(dlg).to_contain_text("无法预览")
    expect(dlg.get_by_role("button", name="下载原件")).to_be_enabled()
    expect(canvas).to_have_count(0)
    page.keyboard.press("Escape")
    page.evaluate(
        """n => {
          window.AstrBotPluginView.apiPost=async ()=>({ok:true,data:btoa("x".repeat(n))});
        }""",
        len(pdf),
    )
    show.click()
    expect(dlg).to_contain_text("无法预览")
    expect(dlg.get_by_role("button", name="下载原件")).to_be_enabled()


def test_attachment_draft_feedback(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      const item={id:"a",dir_id:"inbox",title:"旧标题",filename:"img.png",ext:"png",
        aliases:[],status:"active",byte_size:3,version_note:"v2"};
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==="ai_draft")return new Promise(resolve=>window.finishDraft=resolve);
        if(v.action==="update") Object.assign(item,v);
        return {ok:true,stats:{used:3,quota:1024,max:1024,logical:3},
          directories:[{id:"inbox",name:"待整理",visibility:"admin_only",targets:[]}],
          items:[item]};
      };
    }""")
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.locator(".att-row").click()
    generate = root.get_by_role("button", name="生成描述草稿")
    toast = page.locator("#panel-toast")
    generate.click()
    expect(toast).to_have_text("正在生成描述草稿…", timeout=1000)
    expect(generate).to_be_disabled()
    literal = '<img id="injected">'
    page.evaluate(
        """s=>window.finishDraft({ok:true,draft:{
      title:s,when_to_send:s,aliases:[s],summary:s}})""",
        literal,
    )
    expect(toast).to_contain_text("草稿已生成")
    expect(generate).to_be_enabled()
    generate.click()
    page.evaluate("s=>window.finishDraft({ok:true,draft:{title:s}})", literal)
    expect(toast).to_contain_text("仅生成部分字段")
    generate.click()
    page.evaluate("window.finishDraft({ok:false,reason:'生成失败'})")
    expect(toast).to_contain_text("生成失败")
    root.get_by_role("button", name="保存修改").click()
    expect(toast).to_have_text("附件修改已保存")
    root.get_by_role("button", name="返回列表").click()
    root.locator(".att-row").click()
    for name in ("title", "when_to_send", "summary"):
        expect(root.locator(f'[name="{name}"]')).to_have_value(literal)
    expect(root.locator(".chip")).to_contain_text(literal)
    expect(root.locator('[name="version_note"]')).to_have_value("v2")
    expect(page.locator("#injected")).to_have_count(0)


def test_attachment_editor(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if (v.action==='overview') return {ok:true,stats:{used:0,quota:1048576,max:1024,logical:0},
          directories:[{id:'inbox',name:'待整理',visibility:'admin_only',targets:[]},
            {id:'pub',name:'销售',visibility:'selected',targets:['saved@chatroom','alice','unknown']}],
          items:[{id:'att_00000001',dir_id:'inbox',title:'报告',filename:'doc'.repeat(35)+'.txt',ext:'txt',
             status:'disabled',aliases:['旧称'],file_revision:1,source_kind:'chat',byte_size:8,
             mime_type:'text/plain',sha256:'a'.repeat(64),send_count:3}]};
        if(v.action==='target_names' && v.id==='pub')
          return new Promise(resolve=>window.showNames=()=>resolve({
            ok:true,names:{'saved@chatroom':'研发群',alice:'小林',unknown:'旧会话'}
          }));
        if(v.action==='targets')return {ok:false,reason:'请检查连接或手动填写会话 ID。'};
        window.edited=v; return {ok:true};
      }
      window.AstrBotPluginView.download=async ()=>{throw new Error("409");};
    }""")
    page.click("#attachments-tab", timeout=2000)
    root = page.locator("#attachments-view")
    expect(root.get_by_text("已发 3 次", exact=True)).to_be_visible(timeout=1000)
    expect(page.locator("#panel-toast")).to_be_hidden()
    root.get_by_role("button", name="刷新", exact=True).click()
    expect(page.locator("#panel-toast")).to_have_text("附件库已刷新", timeout=1000)
    for width in (320, 900, 1280):
        page.set_viewport_size({"width": width, "height": 760})
        assert root.evaluate("el => el.scrollWidth <= el.clientWidth")
    expect(root.get_by_role("button", name="复制附件 ID")).to_be_visible()
    page.set_viewport_size({"width": 420, "height": 640})
    root.locator('[data-folder="pub"]').click()
    root.get_by_role("button", name="编辑目录权限").click()
    dlg = root.locator("dialog")
    page.wait_for_function("!!window.showNames", timeout=1500)
    expect(dlg.get_by_text("unknown", exact=True)).to_be_visible()
    dlg.get_by_role("button", name="移除unknown").click()
    page.evaluate("window.showNames()")
    expect(dlg.get_by_text("旧会话", exact=True)).to_have_count(0)
    expect(dlg.get_by_text("研发群", exact=True)).to_be_visible(timeout=1000)
    expect(dlg.get_by_text("小林", exact=True)).to_be_visible()
    dlg.get_by_role("button", name="移除小林").click()
    dlg.get_by_role("button", name="查找好友").click()
    expect(dlg.locator(".af-note")).to_contain_text("手动填写")
    ids = dlg.locator('[name="targets"]')
    dlg.get_by_text("手动编辑会话 ID").click()
    expect(ids).to_have_value("saved@chatroom")
    expect(ids).to_be_editable()
    dlg.get_by_role("button", name="关闭").click()
    root.locator('[data-folder=""]').click()
    root.locator('[name="search"]').fill("报告")
    root.locator('[name="filter"]').select_option("disabled")
    root.locator(".af-list button").click()
    root.get_by_role("button", name="返回列表").click()
    expect(root.locator('[name="search"]')).to_have_value("报告")
    expect(root.locator('[name="filter"]')).to_have_value("disabled")
    root.locator(".af-list button").click()
    root.get_by_role("button", name="下载").click()
    expect(page.locator("#panel-toast")).to_contain_text("无法下载原件", timeout=500)
    expect(root.locator(".af-note")).to_be_empty()
    root.locator("summary").click()
    audit = root.locator("details dl")
    expect(audit).to_contain_text("来源方式", timeout=1000)
    assert audit.evaluate("el => el.scrollWidth <= el.clientWidth")
    for value in ["text/plain", "a" * 64, "共 3 次"]:
        expect(audit).to_contain_text(value)
    expect(root.get_by_role("button", name="保存修改")).to_be_disabled()
    root.locator('[name="stem"]').fill("新版.exe")
    expect(root.get_by_text("有未保存修改")).to_be_visible()
    expect(root.get_by_text("最终展示：新版.exe.txt")).to_be_visible()
    aliases = root.locator('[name="aliases"]')
    root.get_by_role("button", name="移除别名 旧称").click()
    aliases.fill("价格，报价,价格")
    aliases.press("Enter")
    expect(root.get_by_text("2/8", exact=True)).to_be_visible()
    root.get_by_role("button", name="移除别名 价格").click()
    root.get_by_role("button", name="移除别名 报价").click()
    for invalid in ["a" * 31, ",".join(map(str, range(9)))]:
        aliases.fill(invalid)
        root.get_by_role("button", name="保存修改").click()
        expect(page.locator("#panel-toast")).to_contain_text("最多 8 个")
        assert page.evaluate("!window.edited")
    aliases.fill("")
    page.locator('#attachments-view [name="status"]').check()
    page.locator('#attachments-view [name="dir_id"]').select_option("pub")
    assert page.evaluate("!window.edited")
    page.get_by_role("button", name="保存修改").click()
    page.get_by_role("button", name="确认保存").click()
    page.wait_for_function("window.edited?.status==='active' && window.edited.dir_id==='pub'")
    assert page.evaluate("window.edited.filename==='新版.exe.txt' && !window.edited.aliases.length")
    toast = page.locator("#panel-toast")
    expect(toast).to_have_text("附件修改已保存")
    expect(toast).to_be_hidden(timeout=4000)


def test_attachment_upload_and_late_response(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.set_default_timeout(2500)
    page.evaluate("""() => {
      const data={ok:true,stats:{used:0,quota:1048576,max:1024,logical:0},
         directories:[{id:'inbox',name:'待整理',visibility:'admin_only',targets:[]}],items:[]};
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==='overview')return data;
        if(v.action==='commit_upload')window.committed=v;
        if(v.action==='discard')window.discarded=v;
        return {ok:true};
      };
      window.AstrBotPluginView.upload=async (endpoint,file)=>{
        if(endpoint.includes("?"))throw new Error("Plugin bridge endpoint is invalid.");
        window.uploadEndpoint=endpoint;
        const upload={ok:true,filename:file.name,upload_id:'01',draft:{title:'初稿'}};
        if(file.name==='late.txt')return new Promise(r=>window.releaseLate=()=>r(upload));
        return upload;
      }
    }""")
    page.click("#attachments-tab")
    for name in ["first.txt", "late.txt"]:
        page.get_by_role("button", name="上传文件").click()
        page.locator("#attachments-view input[type=file]").set_input_files(
            dict(name=name, mimeType="text/plain", buffer=b"data")
        )
        if name == "first.txt":
            page.wait_for_function(
                "window.uploadEndpoint || document.querySelector('dialog .af-note').textContent"
            )
            assert not page.locator("dialog .af-note").inner_text()
            assert (
                page.evaluate("window.uploadEndpoint") == "connection/attachments/upload/native-1"
            )
            aliases = page.locator('dialog [name="aliases"]')
            aliases.fill("合同，报价")
            aliases.press("Enter")
            aliases.fill("文档")
            page.get_by_role("button", name="入库").click()
            page.wait_for_function("!!window.committed")
            assert page.evaluate("window.committed.aliases") == ["合同", "报价", "文档"]
            page.wait_for_function(
                "window.committed?.title==='初稿' && window.committed.dir_id==='inbox'"
            )
    page.wait_for_function("!!window.releaseLate")
    page.evaluate("""() => {
      const select=document.getElementById('robot-select');
      select.value='native-2';select.dispatchEvent(new Event('change'));window.releaseLate();
    }""")
    expect(page.locator("#attachments-view dialog")).to_have_count(0)
    expect(page.locator("#attachments-view")).not_to_contain_text("late.txt")
    page.wait_for_function(
        "window.discarded?.bot_id==='native-1' && window.discarded.upload_id==='01'"
    )


def test_attachment_selection_checks(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.set_default_timeout(2500)
    page.evaluate("""() => {
      window.uploads=0;
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==='overview')return {ok:true,auto:false,blocked_extensions:['py'],
          stats:{used:3,reserved:2,quota:10,max:8,logical:3,missing:1,orphans:0},
          directories:[{id:'pub',name:'销售',visibility:'public',targets:[]}],
          items:[{id:'a',title:'报价',dir_id:'pub',ext:'txt',filename:'doc.txt',
                  aliases:[],status:'active',byte_size:3}]};
        if(v.action==='ai_draft')return {ok:true,draft:{title:'模型草稿'}};
        return {ok:true};
      };
      window.AstrBotPluginView.upload=async (_,f)=>({ok:true,filename:f.name,
        upload_id:String(++window.uploads),draft:{title:'test'}});
    }""")
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    expect(root.locator(".af-note")).to_contain_text("缺失")
    expect(root.get_by_text("清理过期残片")).to_have_count(0)
    root.locator('[data-folder="pub"]').click()
    dlg = root.locator("dialog")
    file = dlg.locator("input[type=file]")
    for replace in (False, True):
        if replace:
            root.locator(".af-list button").filter(has_text="报价").click()
        root.get_by_role("button", name="替换新版" if replace else "上传文件").click()
        auto = dlg.locator('[name="auto"]')
        expect(auto).not_to_be_checked()
        if not replace:
            auto.check()
        submit = dlg.get_by_role("button", name="确认替换" if replace else "入库")
        for name, size in [("x.PY", 1), ("x.txt", 6), ("large.txt", 9)]:
            file.set_input_files(dict(name="ok.txt", mimeType="text/plain", buffer=b"12345"))
            expect(submit).to_be_visible()
            expect(dlg.locator('[name="version_note"]')).to_have_attribute("maxlength", "60")
            if not replace and auto.is_checked():
                expect(dlg.locator('[name="title"]')).to_have_value("模型草稿")
                auto.uncheck()
                expect(dlg.locator("p")).to_contain_text("无法撤回")
            before = page.evaluate("window.uploads")
            file.set_input_files(dict(name=name, mimeType="text/plain", buffer=b"x" * size))
            expect(dlg.locator(".af-note")).not_to_be_empty()
            expect(submit).to_have_count(0)
            assert page.evaluate("window.uploads") == before
        dlg.get_by_role("button", name="关闭").click()


def test_attachment_directory_picker(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, {"state": "connected", "wechat_online": True})
    page.evaluate("""() => {
      window.AstrBotPluginView.apiPost=async (_,v)=>{
        if(v.action==='overview')return {ok:true,fallback:true,items:[],
          directories:[{id:'inbox',name:'待整理',visibility:'admin_only',targets:[]}],
          stats:{used:0,quota:1024,logical:0}};
        const suffix=v.friends?'':'@chatroom';
        return {ok:true,items:['甲','乙'].map(name=>({name,room:name+suffix,
          rule:v.friends?'私聊':'仅 @ 回复'}))};
      };
    }""")
    page.click("#attachments-tab")
    root = page.locator("#attachments-view")
    root.get_by_role("button", name="新建").click()
    expect(root).not_to_contain_text("使用插件数据目录保存附件", timeout=500)
    dlg = root.locator("dialog")
    close = dlg.get_by_role("button", name="关闭")
    assert close.locator("svg").count() == 1 and not close.inner_text()
    dlg.get_by_role("radio", name="仅指定会话").check(timeout=1200)
    for action, label in [("查找群聊", "仅 @ 回复"), ("查找好友", "私聊")]:
        dlg.get_by_role("button", name=action).click()
        items = dlg.locator("label:has(input[type=checkbox])").filter(has_text=label)
        expect(items).to_have_count(2)
        first, second = [item.bounding_box() for item in items.all()]
        assert second["y"] > first["y"] + first["height"]
        items.first.click()
    expect(dlg.get_by_role("button", name="移除甲")).to_have_count(2)
    expect(dlg.locator('[name="targets"]')).to_have_value("甲@chatroom\n甲")


def test_panel_navigation_on_small_screens(page):
    open_view(page, [{"id": "native-1"}])
    nav = page.get_by_role("navigation", name="面板页面")
    buttons = nav.get_by_role("button")
    for width in (320, 420):
        page.set_viewport_size({"width": width, "height": 640})
        boxes = [button.bounding_box() for button in buttons.all()]
        assert len(boxes) == 4
        assert len({box["y"] for box in boxes}) == 1
        assert all(box["height"] >= 44 for box in boxes)
        bounds = nav.bounding_box()
        assert boxes[-1]["x"] + boxes[-1]["width"] == bounds["x"] + bounds["width"]

    page.emulate_media(forced_colors="active")
    buttons.first.focus()
    page.keyboard.press("Tab")
    expect(buttons.nth(1)).to_be_focused()
    expect(buttons.nth(1)).to_have_css("outline-style", "solid")
    expect(nav.locator('[aria-pressed="true"]')).to_have_css("text-decoration-line", "underline")


def test_panel_shared_control_styles(page):
    open_view(page, [{"id": "native-1"}])
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.evaluate("""() => {
      const group={room:"r@chatroom",name:"开发群",role:"管理员",joined:true};
      window.AstrBotPluginView.apiPost=async (path,args)=>{
        if(path==="connection/attachments")return {ok:true,items:[],directories:[],
          stats:{used:0,logical:0,quota:1024}};
        if(path==="connection/profile")return {profile:{nickname:"小橘",region:{},cover:{}},
          revision:"rev",editable:true};
        if(args.action==="list")return {items:[group],scope:"s"};
        return {group,editable:true,revision:"rev"};
      };
    }""")
    page.set_default_timeout(2000)

    def styles(selector):
        return page.locator(selector).first.evaluate("""el=>{
          const s=getComputedStyle(el);
          return [s.fontFamily,s.fontSize,s.fontWeight,s.lineHeight,s.borderRadius,
                  s.padding,s.backgroundColor,s.color];
        }""")

    def dialog_styles(title, field, save):
        return {
            "title": styles(title),
            "close": styles('dialog[open] [aria-label="关闭"]'),
            "input": styles(field),
            "save": styles(save),
            "dialog": styles("dialog[open]"),
        }

    for view in ("overview", "account", "groups", "attachments"):
        assert styles(f"#{view}-view")[1] == "12px"

    refresh = styles("#test-connection")
    page.click("#attachments-tab")
    page.locator("#attachments-view [data-folder]").wait_for()
    reference_button = styles("#attachments-view .volume-actions button")
    page.get_by_role("button", name="新建").click()
    reference = dialog_styles(
        "dialog[open] h3", 'dialog[open] [name="name"]', "dialog[open] .btn-primary"
    )
    page.keyboard.press("Escape")
    page.click("#account-tab")
    page.click("#edit-profile")
    account = dialog_styles(
        "#dialog-title", "#profile-input-nickname", "#dialog-body .profile-write"
    )
    page.keyboard.press("Escape")
    page.click("#groups-tab")
    page.click("#groups-view .item")
    group_tabs = page.locator("#groups-view [data-tab]")
    expect(group_tabs).to_have_count(3)
    assert all(tab.bounding_box()["height"] >= 44 for tab in group_tabs.all())
    page.get_by_role("button", name="编辑群名称").click()
    group = dialog_styles("#group-title", "#group-value", "#group-form button:last-child")
    assert refresh == reference_button
    assert account == reference
    assert group == reference


def test_unified_toast_states_durations_modals_and_safety(page):
    page.clock.install()
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      const size = 26 * 1024 * 1024;
      const group = {room: "r@chatroom", name: "开发群", role: "管理员", rule: "仅 @ 回复",
                     joined: true, notice: "旧公告", owner: "owner", saved: false};
      window.groupMode = "defer";
      window.AstrBotPluginView.download = async () => { throw new Error("blocked"); };
      window.AstrBotPluginView.apiPost = async (path, args) => {
        if (path === "connection/groups") {
          if (args.action === "list") return {scope: "s", items: [group]};
          if (args.action === "detail") return {group, revision: "v", editable: true};
          if (args.action === "name") {
            if (window.groupMode === "xss") {
              return {reason: '<img id="toast-xss" src=x onerror=1>'};
            }
            return new Promise(resolve => {
              window.finishGroupSave = () => {
                group.name = args.value;
                resolve({status: "accepted"});
              };
            });
          }
          return {status: "accepted"};
        }
        if (path === "connection/attachments") {
          if (args.action === "preview") return {ok: false, reason: "stop"};
          return {
            ok: true,
            stats: {used: size, quota: 100 * 1024 * 1024, max: 100 * 1024 * 1024, logical: size},
            directories: [{id: "inbox", name: "待整理", visibility: "admin_only", targets: []}],
            items: [{id: "bigvid", dir_id: "inbox", title: "大视频", filename: "big.mp4",
                     ext: "mp4", status: "active", aliases: [], source_kind: "chat",
                     sha256: "hash", byte_size: size}],
          };
        }
        return {profile: {nickname: "小橘", region: {}, cover: {}},
                revision: "rev", editable: true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    toast = page.locator("#panel-toast")

    expect(toast).to_have_count(1)
    for old_id in ("#profile-toast", "#group-toast", "#attachment-toast"):
        expect(page.locator(old_id)).to_have_count(0)

    def icon_content():
        return toast.evaluate("node => getComputedStyle(node, '::before').content")

    # Groups: validation error inside modal uses unified error state, badge, and 3500ms timeout.
    page.locator("#groups-tab").click()
    page.locator("#groups-view .item").click()
    page.get_by_role("button", name="编辑群名称").click()
    page.locator("#group-value").fill("")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(toast).to_have_text("群名称不能为空")
    expect(toast).to_have_attribute("data-state", "error")
    expect(toast).to_be_in_viewport()
    assert toast.evaluate("node => node.matches(':popover-open')")
    assert "!" in icon_content()
    page.clock.fast_forward(2800)
    expect(toast).to_be_visible()
    page.clock.fast_forward(1000)
    expect(toast).to_be_hidden()

    # Closing the modal clears a modal error toast immediately.
    page.get_by_role("button", name="保存", exact=True).click()
    expect(toast).to_have_text("群名称不能为空")
    page.get_by_role("button", name="取消").click()
    expect(toast).to_be_hidden()

    # Groups: submit shows persistent loading spinner, then success badge, and hides after 2200ms.
    page.get_by_role("button", name="编辑群名称").click()
    page.locator("#group-value").fill("新群名")
    page.get_by_role("button", name="保存", exact=True).click()
    expect(toast).to_have_text("正在提交…")
    expect(toast).to_have_attribute("data-state", "loading")
    page.clock.fast_forward(4000)
    expect(toast).to_be_visible()
    page.evaluate("window.finishGroupSave()")
    expect(toast).to_have_text("Native 已受理，请以微信实际结果为准。")
    expect(toast).to_have_attribute("data-state", "success")
    assert "✓" in icon_content()
    page.clock.fast_forward(2500)
    expect(toast).to_be_hidden()

    # Groups: untrusted API reason is rendered as literal text.
    page.evaluate("window.groupMode = 'xss'")
    page.get_by_role("button", name="编辑群名称").click()
    page.locator("#group-value").fill("异常群名")
    page.get_by_role("button", name="保存", exact=True).click()
    literal = '<img id="toast-xss" src=x onerror=1>'
    expect(toast).to_have_text(literal)
    expect(toast).to_have_attribute("data-state", "error")
    expect(page.locator("#toast-xss")).to_have_count(0)
    page.get_by_role("button", name="取消").click()
    expect(toast).to_be_hidden()

    # Attachments: error toast stays visible past old 2200ms timeout and hides after 3500ms.
    page.locator("#attachments-tab").click()
    root = page.locator("#attachments-view")
    root.locator(".att-row").click()
    root.get_by_role("button", name="下载").click()
    expect(toast).to_contain_text("无法下载原件")
    expect(toast).to_have_attribute("data-state", "error")
    page.clock.fast_forward(2500)
    expect(toast).to_be_visible()
    page.clock.fast_forward(1300)
    expect(toast).to_be_hidden()

    # Closing an attachment dialog hides its toast without removing #panel-toast from the DOM.
    root.get_by_role("button", name="播放视频").click()
    root.locator("dialog").get_by_role("button", name="仍要在线播放").click()
    expect(toast).to_have_text("stop")
    expect(toast).to_have_attribute("data-state", "error")
    root.locator("dialog").get_by_role("button", name="关闭").click()
    expect(toast).to_be_hidden()
    expect(toast).to_have_count(1)
    root.get_by_role("button", name="刷新", exact=True).click()
    expect(toast).to_have_text("附件库已刷新")

    # Cross-tab switch does not clobber an active panel loading toast; robot switch clears it.
    page.locator("#test-connection").click()
    expect(toast).to_have_text("正在刷新…")
    expect(toast).to_have_attribute("data-state", "loading")
    page.locator("#groups-tab").click()
    expect(toast).to_have_text("正在刷新…")
    expect(toast).to_have_attribute("data-state", "loading")
    complete(page, dict(health="online", state="connected", wechat_online=True), 1)
    expect(toast).to_have_text("连接状态已刷新，暂无统计数据")
    expect(page.locator("#robot-select")).to_be_enabled()
    page.locator("#robot-select").select_option("native-2")
    expect(toast).to_be_hidden()


def test_upload_dialogs_consistency(page):
    from test_native_client import VALID_PNG

    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const profile = {nickname: "小橘", avatarAvailable: false, accountId: "a", cover: {}};
      window.AstrBotPluginView.apiPost = async (path, args) => {
        if (path === "connection/attachments") {
          return {
            ok: true,
            auto: false,
            stats: {used: 0, quota: 1048576, max: 1048576, logical: 0},
            directories: [{id: "inbox", name: "待整理", visibility: "admin_only", targets: []}],
            items: [],
          };
        }
        return {profile, revision: "rev", editable: true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.set_default_timeout(2000)

    def dropzone_style(selector):
        return page.locator(selector).evaluate("""el => {
          const s = getComputedStyle(el);
          const svg = el.querySelector("svg");
          const icon = svg ? getComputedStyle(svg) : null;
          return {
            borderStyle: s.borderStyle,
            borderRadius: s.borderRadius,
            backgroundColor: s.backgroundColor,
            padding: s.padding,
            iconWidth: icon?.width,
            iconHeight: icon?.height,
          };
        }""")

    page.click("#attachments-tab")
    page.get_by_role("button", name="上传文件").click()
    attach_style = dropzone_style("#attachments-view dialog .dropzone")
    assert attach_style["iconWidth"] == "20px"
    assert attach_style["iconHeight"] == "20px"
    page.keyboard.press("Escape")

    page.click("#account-tab")
    dlg = page.locator("#profile-dialog")
    for opener in ("#profile-avatar", "#change-cover"):
        page.click(opener)
        expect(dlg.locator(".dropzone")).to_be_visible()
        assert dropzone_style("#profile-dialog .dropzone") == attach_style
        foot = dlg.locator(".dlg-foot")
        expect(foot.get_by_role("button", name="取消")).to_be_visible()
        confirm = foot.get_by_role("button", name="确认更换")
        expect(confirm).to_be_disabled()
        foot.get_by_role("button", name="取消").click()
        expect(dlg).to_be_hidden()

    page.click("#change-cover")
    xss_name = '<img id="drop-xss">.png'
    dlg.locator("input[type=file]").set_input_files(
        {"name": xss_name, "mimeType": "image/png", "buffer": VALID_PNG}
    )
    expect(dlg.locator(".dropzone strong")).to_have_text(xss_name)
    expect(page.locator("#drop-xss")).to_have_count(0)
    expect(dlg.locator(".photo-stage")).to_be_visible()
    expect(dlg.locator(".photo-canvas-wrap canvas")).to_be_visible()
    expect(dlg.locator(".photo-zoom output")).to_have_text("100%")
    expect(dlg.get_by_role("button", name="确认更换")).to_be_enabled()
    slider = dlg.get_by_label("缩放")
    slider.fill("1.5")
    expect(dlg.locator(".photo-zoom output")).to_have_text("150%")

    page.set_viewport_size({"width": 320, "height": 640})
    assert dlg.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    dlg.get_by_role("button", name="取消").click()
    page.click("#edit-profile")
    assert page.evaluate("document.getElementById('dialog-body').ondrop === null")
    assert page.evaluate("document.getElementById('dialog-body').ondragover === null")
    assert page.evaluate("document.getElementById('dialog-body').ondragleave === null")


def test_group_refresh_sync_removal_and_xss(page):
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      window.groupCalls = [];
      const xssName = '<img id="grp-xss" src=x onerror=1>';
      window.groupsDb = [
        {room: "j@chatroom", name: xssName, role: "普通成员", rule: "仅 @ 回复",
         joined: true, owner: "o", saved: false},
        {room: "u@chatroom", name: "未知群", role: "身份未知", rule: "仅 @ 回复",
         joined: false, owner: "o", saved: false},
      ];
      window.pageMode = "normal";
      window.AstrBotPluginView.apiPost = async (path, args) => {
        if (path !== "connection/groups") return {};
        window.groupCalls.push(args);
        if (args.action === "cancel_sync") {
          window.cancelledSync = true;
          return {ok: true};
        }
        if (args.action === "list") {
          if (!args.cursor && window.pageMode === "empty_page1") {
            return {scope: "s1", items: [], cursor: "p2", can_enumerate: true};
          }
          return {scope: "s1", items: [...window.groupsDb], cursor: "", can_enumerate: true};
        }
        if (args.action === "detail") {
          const item = window.groupsDb.find(g => g.room === args.room);
          return {group: item, revision: "r", editable: false};
        }
        if (args.action === "sync") {
          if (args.room === "u@chatroom") {
            window.groupsDb = window.groupsDb.filter(g => g.room !== "u@chatroom");
            return {ok: true, outcome: "left", removed: true, group: null};
          }
          const item = window.groupsDb.find(g => g.room === args.room);
          return {ok: true, outcome: "joined", removed: false, group: item};
        }
        if (args.action === "sync_status") {
          if (window.pageMode === "defer_sync") {
            return new Promise(resolve => { window.finishSyncStatus = resolve; });
          }
          if (window.pageMode === "partial_sync") {
            return {
              ok: true, checked: 3, joined: 1, left: 1, deleted: 0,
              unknown: 0, failed: 1, partial: true
            };
          }
          window.groupsDb = window.groupsDb.filter(g => g.room !== "u@chatroom");
          return {
            ok: true, checked: 3, joined: 1, left: 1, deleted: 1,
            unknown: 0, failed: 0, partial: false
          };
        }
        return {ok: true};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.set_default_timeout(2500)

    page.click("#groups-tab")
    root = page.locator("#groups-view")
    xss_name = '<img id="grp-xss" src=x onerror=1>'
    expect(root.locator("#group-entries .item strong")).to_have_count(2)
    expect(root.locator("#group-entries .item strong").first).to_have_text(xss_name)
    expect(page.locator("#grp-xss")).to_have_count(0)

    # Removed UI elements must not exist.
    for selector in (
        ".cat-tabs",
        "#group-sync-summary",
        '[data-do="sync_status"]',
        '[data-do="hide"]',
        '[data-do="unhide"]',
    ):
        expect(root.locator(selector)).to_have_count(0)

    # Search term with HTML stays literal and causes no injection.
    xss_search = '<svg id="search-xss">'
    root.locator("#group-search").fill(xss_search)
    expect(root.locator("#group-search")).to_have_value(xss_search)
    expect(page.locator("#search-xss")).to_have_count(0)

    # Empty filtered page preserves 加载更多.
    page.evaluate("window.pageMode = 'empty_page1'")
    root.locator("#group-search").fill("")
    expect(root.get_by_role("button", name="加载更多")).to_be_visible()
    root.get_by_role("button", name="加载更多").click()
    expect(root.locator("#group-entries .item")).to_have_count(2)

    # Single-group sync removing current group clears detail and removes from list.
    page.evaluate("window.pageMode = 'normal'")
    root.locator("#group-entries .item").nth(1).click()
    root.get_by_role("button", name="同步群资料").click()
    expect(page.locator("#panel-toast")).to_have_text("已确认退群，已从列表移除")
    expect(root.locator("#group-entries .item")).to_have_count(1)
    expect(root.locator("#group-detail")).to_be_empty()

    # Merged refresh calls sync_status then list, cleans left/deleted groups, and toasts summary.
    page.evaluate("window.groupCalls = []")
    root.get_by_role("button", name="刷新群列表").click()
    expect(page.locator("#panel-toast")).to_have_text("群列表已刷新，已清理 2 个退群或已删群")
    actions = page.evaluate("window.groupCalls.map(c => c.action)")
    assert actions[:2] == ["sync_status", "list"]
    expect(root.locator("#group-entries .item strong")).to_have_text(xss_name)
    expect(page.locator("#grp-xss")).to_have_count(0)

    # Partial sync reports partial status in toast.
    page.evaluate("window.pageMode = 'partial_sync'")
    root.get_by_role("button", name="刷新群列表").click()
    expect(page.locator("#panel-toast")).to_have_text("群列表已刷新（仅完成部分状态同步）")

    # Mobile 320px has no horizontal overflow.
    page.set_viewport_size({"width": 320, "height": 640})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    # Switching robot during active refresh sends cancel_sync and discards late result.
    page.evaluate("window.pageMode = 'defer_sync'")
    root.get_by_role("button", name="刷新群列表").click()
    page.wait_for_function("typeof window.finishSyncStatus === 'function'")
    page.locator("#robot-select").select_option("native-2")
    page.wait_for_function("window.cancelledSync === true")
    page.evaluate(
        "window.finishSyncStatus({ok:true,checked:9,joined:9,left:0,deleted:0,unknown:0,failed:0,partial:false})"
    )
    expect(page.locator("#panel-toast")).to_be_hidden()


def test_account_logout_confirm_cancel_and_rescan(page):
    bot = '<img id="injected" src=x>'
    open_view(page, [{"id": bot}])
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        window.AstrBotPluginView.apiPost = async (path, data) => {
            if (path === 'connection/login/start') {
                window.calls.push([path, data]);
                if (!data?.retry) return {state:'needs_login', qr_available:false};
                return {state:'awaiting_scan', qr_available:true, qr_generation:1};
            }
            if (path !== 'connection/login/logout') return post(path, data);
            window.calls.push([path, data]);
            if (window.deferLogout) {
                return new Promise(resolve => { window.finishLogout = resolve; });
            }
            return {state:'logged_out', remote_confirmed:true};
        };
    }""")
    start_check(page)
    complete(page, {"health": "online", "wechat_online": True, "auth_state": "authenticated"})
    page.locator("#account-tab").click()
    logout = page.locator("#logout-account")
    expect(logout).to_be_visible()
    logout.click()
    modal = page.locator("#profile-dialog")
    modal.get_by_text("取消", exact=True).click()
    assert not page.evaluate("calls.some(c => c[0].endsWith('/logout'))")
    page.evaluate("window.deferLogout = true")
    logout.click()
    expect(modal).to_contain_text(bot)
    expect(page.locator("#injected")).to_have_count(0)
    modal.get_by_text("确认退出", exact=True).click()
    toast = page.locator("#panel-toast")
    expect(toast).to_have_text("正在退出微信登录…")
    page.evaluate("window.finishLogout({state:'logged_out', remote_confirmed:true})")
    page.wait_for_function("pendingChecks.length === 2")
    assert page.evaluate("calls.filter(c => c[0].endsWith('/logout'))") == [
        ["connection/login/logout", {"bot_id": bot, "confirm": True}]
    ]
    complete(page, offline_result(), 1)
    expect(toast).to_contain_text("微信已退出登录")
    expect(logout).to_be_hidden()
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.evaluate("calls.some(c => c[0].endsWith('/start'))")
    page.get_by_text("重新登录", exact=True).click(timeout=3000)
    expect(page.locator("#login-qr")).to_be_visible()
    starts = page.evaluate("calls.filter(c => c[0].endsWith('/start')).map(c => c[1])")
    assert starts == [{"bot_id": bot}, {"bot_id": bot, "retry": True}]


def test_uncertain_logout_needs_review_requires_explicit_retry(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        window.AstrBotPluginView.apiPost = async (path, data) => {
            if (path === 'connection/login/start') {
                window.calls.push([path, data]);
                if (!data?.retry) return {state:'needs_review', qr_available:false};
                return {state:'awaiting_scan', qr_available:true, qr_generation:1};
            }
            return post(path, data);
        };
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-status")).to_contain_text("待确认")
    expect(page.locator("#login-retry")).to_be_visible()
    expect(page.locator("#login-qr")).to_be_hidden()
    assert page.evaluate("calls.filter(c => c[0].endsWith('/start')).map(c => c[1])") == [
        {"bot_id": "native-1"}
    ]
    page.locator("#login-retry").click()
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.filter(c => c[0].endsWith('/start')).map(c => c[1])") == [
        {"bot_id": "native-1"},
        {"bot_id": "native-1", "retry": True},
    ]


def test_account_hero_dark_mode_and_legend_parity(page):
    open_view(page, [{"id": "native-1"}])
    page.set_viewport_size({"width": 1280, "height": 720})
    page.evaluate("""() => {
        document.documentElement.dataset.theme = 'dark';
        window.accountRows = [
          {current:true, label:'主号', account_id:'wxdev', bound:true,
           authenticated:true, online:false, removable:false},
          {current:false, label:'备用', account_id:'wx_bak', bound:false,
           authenticated:false, online:false, removable:true}
        ];
    }""")
    start_check(
        page,
    )
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": False,
            "health": "offline",
            "auth_state": "authenticated",
            "reason": "微信账号当前不在线",
        },
    )
    page.locator("#account-tab").click()
    legend = page.locator(".account-legend")
    for text in ("在线", "重连中", "离线"):
        expect(legend).to_contain_text(text)
    hero_svg = page.locator(".account-hero > svg")
    expect(hero_svg).to_be_visible()
    fills = hero_svg.evaluate(
        "svg => [...svg.querySelectorAll('circle, path')]"
        ".map(n => { const f = n.getAttribute('fill'); "
        "return f && f !== 'none' ? f : n.getAttribute('stroke'); })"
    )
    assert all(val and val.startswith("var(--hero-") for val in fills)
    assert len(fills) == 8
    expect(page.locator("#profile-notice")).to_have_text("")
    expect(page.locator(".account-pane")).not_to_contain_text("账号 ID")


def test_manage_accounts_add_reopen_switch_qr_and_remove(page):
    page.set_default_timeout(4000)
    open_view(page, [{"id": "native-1"}])
    page.set_viewport_size({"width": 1280, "height": 720})
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        const accounts = [
            {account_id:'a', nickname:'A1', alias:'alice_wx', label:'', bound:true, current:true,
             authenticated:false, online:false, removable:false}
        ];
        const syncRemovable = () => {
            for (const a of accounts) a.removable = accounts.length > 1 && !a.authenticated;
        };
        window.setAccountAuth = (id, auth) => {
            for (const a of accounts) {
                a.authenticated = a.account_id === id ? auth : false;
                a.online = a.authenticated;
            }
            syncRemovable();
        };
        window.AstrBotPluginView.apiPost = async (endpoint, p) => {
            if (endpoint !== 'connection/login/accounts') return post(endpoint,p);
            window.calls.push([endpoint,p]);
            if (window.accountsError && p.action !== 'list') {
                return {reason: window.accountsError};
            }
            if (p.action === 'rename') {
                accounts.find(a => a.account_id === p.account_id).label = p.label;
            }
            if (p.action === 'add') {
                accounts.push({
                    account_id:'wx_new', label:p.label, bound:false, current:false,
                    authenticated:false, online:false, removable:true
                });
                syncRemovable();
                return {accounts: accounts.map(a => ({...a})), created_account_id:'wx_new'};
            }
            if (p.action === 'remove') {
                const idx = accounts.findIndex(a => a.account_id === p.account_id);
                const removed = accounts.splice(idx, 1)[0];
                if (removed?.current && accounts.length) accounts[0].current = true;
                syncRemovable();
                const active = accounts.find(a => a.current);
                return {
                    bot_id: active?.account_id === 'a' ? 'native-1' : 'new-bot',
                    accounts: accounts.map(a => ({...a})),
                };
            }
            if (p.action === 'switch') {
                if (p.logout) {
                    for (const a of accounts) a.authenticated = a.online = false;
                }
                for (const a of accounts) a.current = a.account_id === p.account_id;
                syncRemovable();
                return {
                    bot_id: p.account_id === 'a' ? 'native-1' : 'new-bot',
                    ...(p.logout ? {remote_confirmed: true} : {}),
                };
            }
            return {accounts: accounts.map(a => ({...a}))};
        };
    }""")
    start_check(page)
    complete(page, offline_result())
    rows = page.locator("#account-list")
    detail = page.locator("#account-detail")
    toast = page.locator("#panel-toast")
    expect(detail.get_by_text("移除", exact=True)).to_have_count(0)
    expect(detail.locator(".account-pane")).to_contain_text("微信昵称")
    expect(detail.locator(".account-pane")).to_contain_text("alice_wx")
    expect(detail.locator(".account-footer")).to_contain_text("重新登录")
    page.locator("#add-account").click(timeout=2500)
    expect(page.locator("#account-label")).to_have_value("")
    page.get_by_text("开始扫码", exact=True).click()
    page.wait_for_function("pendingChecks.length > 1")
    complete(page, offline_result(), 1)
    expect(toast).to_contain_text("已切换账号，请扫码登录")
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.filter(c=>c[0].endsWith('/start')).at(-1)[1].bot_id") == "new-bot"

    expect(detail.locator(".account-hero")).to_contain_text("新微信 2")
    expect(detail.locator(".account-hero")).to_contain_text("未绑定")
    label = '<img id="bad" src=x>'
    edit = detail.get_by_role("button", name="修改备注")
    expect(edit).to_have_text("", timeout=1500)
    expect(edit.locator("svg")).to_be_visible()
    assert edit.evaluate(
        "b => Math.abs(b.parentElement.getBoundingClientRect().right"
        " - b.getBoundingClientRect().right) < 1"
    )
    edit.click()
    page.locator("#account-label").fill(label)
    page.locator("#account-label").press("Enter")
    expect(toast).to_contain_text("备注已更新")
    page.locator("#overview-tab").click()
    page.locator("#overview-switch").click()
    expect(page.locator("#account-menu")).to_contain_text(label)
    page.get_by_text("管理微信账号", exact=True).click()
    edit.click()
    expect(page.locator("#account-label")).to_have_value(label)
    page.locator("#profile-dialog").get_by_text("取消", exact=True).click()
    expect(rows).to_contain_text(label)
    expect(page.locator("#bad")).to_have_count(0)

    # When new-bot logs in, selecting A1 in left list shows Switch + Remove in right detail pane.
    page.evaluate("window.setAccountAuth('wx_new', true)")
    page.locator("#test-connection").click()
    page.wait_for_function("pendingChecks.length > 2")
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": True,
            "health": "online",
            "auth_state": "authenticated",
        },
        2,
    )
    first_row = rows.locator(".account-row").first
    second_row = rows.locator(".account-row").nth(1)
    expect(second_row).to_have_attribute("aria-current", "true")
    expect(detail.get_by_text("移除", exact=True)).to_have_count(0)
    first_row.click()
    expect(detail.get_by_text("切换", exact=True)).to_be_visible()
    expect(detail.get_by_text("移除", exact=True)).to_be_visible()

    # Responsive checks including mobile drill-down and tablet width.
    for width in (320, 420, 820, 1280):
        page.set_viewport_size({"width": width, "height": 720})
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.set_viewport_size({"width": 420, "height": 640})
    expect(page.locator("#account-back")).to_be_visible()
    expect(page.locator("#account-manager")).to_be_hidden()
    page.locator("#account-back").click()
    expect(page.locator("#account-manager")).to_be_visible()
    expect(detail).to_be_hidden()
    first_row.click()
    expect(detail).to_be_visible()
    page.set_viewport_size({"width": 1280, "height": 720})

    # Switching while another account is logged in prompts with the logged-in account name,
    # logs it out on confirmation, switches, and automatically opens the target QR code.
    page.locator("#quick-account").click()
    page.locator("#account-menu .account-row").first.click()
    modal = page.locator("#profile-dialog")
    expect(modal).to_contain_text(label)
    expect(modal).to_contain_text("A1")
    expect(modal.locator(".account-transfer")).to_contain_text("alice_wx")
    expect(page.locator("#bad")).to_have_count(0)
    modal.get_by_text("取消", exact=True).click()
    assert not page.evaluate("calls.some(c=>c[1]?.logout===true)")
    detail.get_by_text("切换", exact=True).click()
    modal.get_by_text("确认退出并切换", exact=True).click()
    page.wait_for_function("pendingChecks.length > 3")
    complete(page, offline_result(), 3)
    expect(toast).to_contain_text("已退出原账号并切换")
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.filter(c=>c[1]?.action==='switch').at(-1)[1]") == {
        "bot_id": "new-bot",
        "action": "switch",
        "account_id": "a",
        "confirm": True,
        "logout": True,
        "source_account_id": "wx_new",
    }
    assert page.evaluate("calls.filter(c=>c[0].endsWith('/start')).at(-1)[1].bot_id") == "native-1"

    # Server error surfaces via toast instead of static hint text.
    page.evaluate("window.accountsError = '模拟错误提示'")
    detail.get_by_text("移除", exact=True).click()
    modal.get_by_text("确认移除", exact=True).click()
    expect(toast).to_contain_text("模拟错误提示")
    page.evaluate("window.accountsError = ''")

    # Removing the currently active logged-out account switches to the remaining one,
    # and once only 1 account remains, the Remove button is hidden.
    detail.get_by_text("移除", exact=True).click()
    modal.get_by_text("取消", exact=True).click()
    expect(rows).to_contain_text("A1")
    detail.get_by_text("移除", exact=True).click()
    modal.get_by_text("确认移除", exact=True).click()
    page.wait_for_function("pendingChecks.length > 4")
    complete(page, offline_result(), 4)
    expect(toast).to_contain_text("微信账号已移除")
    expect(rows).not_to_contain_text("A1")
    expect(rows).to_contain_text(label)
    expect(detail.get_by_text("移除", exact=True)).to_have_count(0)
    assert page.evaluate("calls.filter(c=>c[1]?.action==='remove').length") == 2


def test_adding_account_hides_qr_and_blocks_late_qr_response(page):
    open_view(page, [{"id": "native-1"}])
    page.set_viewport_size({"width": 1280, "height": 720})
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        const accounts = [
            {account_id:'a', nickname:'A1', label:'', bound:true, current:true,
             state:'ready', authenticated:false, online:false, removable:false}
        ];
        window.AstrBotPluginView.apiPost = async (endpoint, p) => {
            if (endpoint !== 'connection/login/accounts') return post(endpoint, p);
            window.calls.push([endpoint, p]);
            if (p.action === 'add') {
                accounts.push({
                    account_id:'wx_b', label:p.label, bound:false, current:false,
                    state:'ready', authenticated:false, online:false, removable:true
                });
                return {accounts: accounts.map(a => ({...a})), created_account_id:'wx_b'};
            }
            return {accounts: accounts.map(a => ({...a}))};
        };
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.locator("#login-qr").get_attribute("src").startswith("data:image/png;base64,")

    # Start a second deferred QR generation before adding account B.
    page.evaluate("""() => {
        window.deferQr = true;
        window.loginStatusResult = {state:'awaiting_scan', qr_available:true, qr_generation:2};
    }""")
    page.wait_for_function("window.pendingQrs.length === 1", timeout=4000)

    page.locator("#add-account").click()
    page.locator("#account-label").fill("账号B")
    page.locator("#account-label").press("Enter")
    rows = page.locator("#account-list .account-row")
    expect(rows.nth(1)).to_have_attribute("aria-current", "true")
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.locator("#login-qr").get_attribute("src")

    # Resolve the delayed QR for account A; it must not reappear under account B.
    page.evaluate("window.pendingQrs[0]({image:'data:image/png;base64,OLDQR', generation:2})")
    page.wait_for_timeout(150)
    expect(page.locator("#login-panel")).to_be_hidden()
    assert not page.locator("#login-qr").get_attribute("src")


def test_pending_reconcile_and_multiple_logged_in_accounts_ui(page):
    open_view(page, [{"id": "native-1"}])
    page.set_viewport_size({"width": 1280, "height": 720})
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        let accounts = [
            {account_id:'a', nickname:'A1', label:'', bound:true, current:true,
             state:'ready', authenticated:true, online:true, removable:false},
            {account_id:'wx_b', nickname:'B2', label:'客服B', bound:true, current:false,
             state:'ready', authenticated:true, online:false, removable:false},
            {account_id:'wx_c', label:'待核查C', bound:false, current:false,
             state:'removing', authenticated:false, online:false, removable:false},
            {account_id:'wx_d', label:'离线D', bound:false, current:false,
             state:'ready', authenticated:false, online:false, removable:true}
        ];
        window.AstrBotPluginView.apiPost = async (endpoint, p) => {
            if (endpoint !== 'connection/login/accounts') return post(endpoint, p);
            window.calls.push([endpoint, p]);
            if (p.action === 'reconcile') {
                accounts = accounts.map(a =>
                    a.account_id === p.account_id ? {...a, state:'ready', removable:true} : a
                );
            }
            if (p.action === 'logout') {
                accounts = accounts.map(a =>
                    a.account_id === p.account_id
                        ? {...a, authenticated:false, online:false, removable:true}
                        : a
                );
                return {remote_confirmed:true, accounts: accounts.map(a => ({...a}))};
            }
            return {accounts: accounts.map(a => ({...a}))};
        };
    }""")
    start_check(page)
    complete(
        page,
        {
            "state": "connected",
            "wechat_online": True,
            "health": "online",
            "auth_state": "authenticated",
        },
    )
    page.locator("#account-tab").click()
    rows = page.locator("#account-list .account-row")
    detail = page.locator("#account-detail")
    toast = page.locator("#panel-toast")

    # Multiple logged-in accounts: offline D warns instead of offering single-source switch.
    rows.nth(3).click()
    expect(detail).to_contain_text("检测到多个账号处于登录状态")
    expect(detail.get_by_text("切换", exact=True)).to_have_count(0)

    # Non-current authenticated B offers explicit logout button.
    rows.nth(1).click()
    detail.get_by_role("button", name="退出登录", exact=True).click()
    page.locator("#profile-dialog").get_by_text("确认退出", exact=True).click()
    expect(toast).to_contain_text("微信已退出登录")
    assert page.evaluate("calls.filter(c=>c[1]?.action==='logout').at(-1)[1]") == {
        "bot_id": "native-1",
        "action": "logout",
        "account_id": "wx_b",
        "confirm": True,
    }

    # Pending removing account C shows 待核查 and 核查状态, calls reconcile on click.
    rows.nth(2).click()
    expect(detail).to_contain_text("待核查")
    expect(detail.get_by_text("移除", exact=True)).to_have_count(0)
    detail.get_by_text("核查状态", exact=True).click()
    expect(toast).to_contain_text("账号状态核查完成")
    assert page.evaluate("calls.filter(c=>c[1]?.action==='reconcile').at(-1)[1]") == {
        "bot_id": "native-1",
        "action": "reconcile",
        "account_id": "wx_c",
        "confirm": True,
    }


def test_quick_add_confirms_logged_in_source_before_switch(page):
    page.set_default_timeout(4000)
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
        const post = window.AstrBotPluginView.apiPost;
        const accounts = [{account_id:'a', nickname:'客服甲', current:true,
                           state:'ready', authenticated:true, online:true}];
        window.AstrBotPluginView.apiPost = async (endpoint, p) => {
            if (endpoint !== 'connection/login/accounts') return post(endpoint, p);
            window.calls.push([endpoint, p]);
            if (p.action === 'add') {
                accounts.push({account_id:'other', label:'并发添加', current:false, state:'ready'});
                accounts.push({account_id:'wx_b', label:p.label, current:false, state:'ready'});
                return {accounts: accounts.map(a => ({...a})), created_account_id:'wx_b'};
            }
            if (p.action === 'switch') {
                for (const item of accounts) {
                    item.current = item.account_id === p.account_id;
                    item.online = item.authenticated = false;
                }
                return {bot_id:'new-bot', remote_confirmed:true};
            }
            return {accounts: accounts.map(a => ({...a}))};
        };
    }""")
    start_check(page)
    complete(page, dict(health="online", wechat_online=True, auth_state="authenticated"))
    dialog = page.locator("#profile-dialog")
    for cancel in (True, False):
        page.locator("#quick-account").click()
        page.locator("#account-menu").get_by_text("＋ 添加微信").click()
        expect(dialog).to_contain_text("客服甲")
        assert not page.evaluate("calls.some(c=>['add','switch'].includes(c[1]?.action))")
        if cancel:
            dialog.get_by_text("取消", exact=True).click()
    dialog.locator("#account-label").fill("客服乙")
    dialog.get_by_text("确认退出并扫码").click()
    page.wait_for_function("pendingChecks.length > 1")
    complete(page, offline_result(), 1)
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.filter(c=>c[1]?.action==='switch').at(-1)[1]") == {
        "bot_id": "native-1",
        "action": "switch",
        "account_id": "wx_b",
        "logout": True,
        "source_account_id": "a",
        "confirm": True,
    }


def test_overview_shows_current_identity_and_toggles_menu(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""window.accountRows = [
        {current:true, account_id:'a', nickname:'客服甲', authenticated:true, online:true}
    ]""")
    start_check(page)
    complete(page, dict(health="online", wechat_online=True, auth_state="authenticated"))
    quick = page.locator("#quick-account")
    expect(quick).to_contain_text("客服甲", timeout=1500)
    refresh = page.locator("#test-connection")
    assert abs(quick.bounding_box()["height"] - refresh.bounding_box()["height"]) <= 1
    menu = page.locator("#account-menu")
    for trigger in (quick, page.locator("#overview-switch")):
        trigger.click()
        expect(menu).to_be_visible()
        trigger.click()
        expect(menu).to_be_hidden(timeout=1500)


def test_new_account_remark_survives_qr_retry_and_redraw(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
        window.accountRows = [{account_id:'a', current:true, bound:false, label:''}];
        window.loginStartResult = {state:'expired',qr_available:false};
        const post = window.AstrBotPluginView.apiPost;
        window.AstrBotPluginView.apiPost = (endpoint, params) => {
            if (endpoint.endsWith('/accounts') && params.action === 'rename') {
                const item = window.accountRows.find(a => a.account_id === params.account_id);
                item.label = params.label;
            }
            return post(endpoint, params);
        };
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator('#account-detail [aria-controls="login-panel"]').click(timeout=3000)
    field = page.locator("#login-label")
    expect(field).to_be_visible(timeout=1500)
    label = '<img id="injected" src=x>'
    field.fill(label)
    page.evaluate("""window.loginStartResult = {
        state:'awaiting_scan',qr_available:true,qr_generation:2
    }""")
    page.locator("#login-retry").click()
    expect(page.locator("#login-qr")).to_be_visible()
    expect(field).to_have_value(label)
    expect(page.locator("#account-list")).to_contain_text(label)
    page.locator("#overview-tab").click()
    page.locator("#account-tab").click()
    expect(field).to_have_value(label)
    expect(page.locator("#injected")).to_have_count(0)


def test_switch_from_other_login_to_enabled_bot_opens_qr(page):
    open_view(page, [{"id": "native-1"}])
    page.set_default_timeout(3500)
    page.evaluate("""() => {
        window.accountRows = [
            {account_id:'a', current:true, bound:true, nickname:'客服甲', authenticated:false},
            {account_id:'b', current:false, bound:true, nickname:'客服乙', authenticated:true}
        ];
        const post = window.AstrBotPluginView.apiPost;
        window.AstrBotPluginView.apiPost = (endpoint, params) => {
            if (endpoint.endsWith('/accounts') && params.action === 'switch') {
                window.calls.push([endpoint, params]);
                window.accountRows[1].authenticated = false;
                return Promise.resolve({bot_id:'native-1', remote_confirmed:true});
            }
            return post(endpoint, params);
        };
    }""")
    start_check(page)
    complete(page, offline_result())
    page.locator("#quick-account").click()
    page.locator("#account-menu .account-row").first.click()
    page.get_by_text("确认退出并切换", exact=True).click()
    page.wait_for_function("pendingChecks.length === 2")
    complete(page, offline_result(), 1)
    expect(page.locator("#login-qr")).to_be_visible()
    assert page.evaluate("calls.filter(c=>c[1]?.action==='switch').at(-1)[1]") == {
        "bot_id": "native-1",
        "account_id": "a",
        "action": "switch",
        "confirm": True,
        "logout": True,
        "source_account_id": "b",
    }
    assert page.evaluate("calls.filter(c=>c[0].endsWith('/start')).at(-1)[1].bot_id") == "native-1"


def test_account_prototype_redraw_keeps_avatar_and_literal_nickname(page):
    import io

    from PIL import Image

    page.goto((VIEW.parents[1] / "docs/account-switch-prototype.html").as_uri())
    page.set_default_timeout(3000)
    page.get_by_label("查看或更换头像").click()
    image = io.BytesIO()
    Image.new("RGB", (16, 16), "green").save(image, format="PNG")
    page.locator('input[type=file]').set_input_files(
        {"name": "photo.png", "mimeType": "image/png", "buffer": image.getvalue()}
    )
    page.get_by_text("确认更换", exact=True).click()
    page.get_by_role("button", name="编辑个人资料").click()
    nickname = '<img id="injected" src=x>'
    page.locator('[name="nick"]').fill(nickname)
    page.get_by_text("保存修改", exact=True).click()
    expect(page.locator("#detail")).to_contain_text(nickname)
    expect(page.locator(".portrait canvas")).to_be_visible(timeout=1500)
    page.get_by_role("button", name="编辑个人资料").click()
    expect(page.locator('[name="nick"]')).to_have_value(nickname)
    expect(page.locator("#injected")).to_have_count(0)


def test_group_permissions_and_pins_escaped(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const group={room:"r@chatroom",name:"<b>群</b>",role:"群主",
                   joined:true,advanced:true,approval:false};
      window.AstrBotPluginView.apiPost=async (_,a)=>{
        if(a.action==="list")return {scope:"s",items:[group]};
        if(a.action==="detail")return {group,revision:"v",editable:true};
        if(a.action==="members")return {items:[{uid:"u",name:"<b>成员</b>",role:"普通成员"}]};
        if(a.action==="pins")return {items:[{selection:"s",summary:"<b>通知</b>"}]};
        if(a.action==="approval")group.approval=a.value;
        return {status:"accepted"};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.set_default_timeout(2000)
    page.click("#groups-tab")
    page.locator("#groups-view .item").click()
    page.get_by_text("群设置", exact=True).click()
    page.get_by_role("switch", name="入群需审批").click()
    page.click("#group-confirm")
    expect(page.get_by_role("switch", name="入群需审批")).to_be_checked()
    for tab, label, text in [
        ("群成员", "设为管理员", "<b>成员</b>"),
        ("群消息置顶", "取消置顶", "<b>通知</b>"),
    ]:
        for _ in range(2):
            page.get_by_text(tab, exact=True).click()
            page.get_by_role("button", name=label, exact=True).click()
            expect(page.locator("#groups-view dialog")).to_contain_text(text)
            assert not page.locator("#groups-view dialog b").count()
            page.keyboard.press("Escape")


def test_group_permission_review_after_lost_response(page):
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const group={room:"r@chatroom",name:"<b>群</b>",role:"群主",
                   joined:true,advanced:true,approval:false,administratorPending:true};
      window.permissionWrites=0;
      window.AstrBotPluginView.apiPost=async (_,a)=>{
        if(a.action==="list")return {scope:"s",items:[group]};
        if(a.action==="detail")return {group,revision:"v",editable:true};
        if(a.action==="members")return {items:[{uid:"u",name:"<b>成员</b>",
          role:group.administratorPending?"普通成员":"管理员",pending:group.administratorPending}]};
        if(a.action==="approval"){
          window.permissionWrites++;
          group.approvalPending=true;
          return {status:"needs_review",reason:"操作结果待核对"};
        }
        if(a.action==="sync"){
          Object.assign(group,{approval:true,approvalPending:false,administratorPending:false});
          return {group,verified:true};
        }
        return {};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.set_default_timeout(2500)
    page.click("#groups-tab")
    page.locator("#groups-view .item").click()
    page.get_by_text("群设置", exact=True).click()
    approval = page.get_by_role("switch", name="入群需审批")
    approval.click()
    page.click("#group-confirm")
    expect(approval).to_be_disabled()
    expect(approval).not_to_be_checked()
    expect(page.locator("#group-pane")).to_contain_text("待核对")
    page.get_by_text("群成员", exact=True).click()
    expect(page.locator("#members-list")).to_contain_text("待核对")
    assert not page.locator("#members-list [data-admin]").count()
    page.get_by_role("button", name="同步群资料").click()
    expect(page.locator("#members-list")).to_contain_text("移除管理员")
    expect(page.locator("#members-list")).to_contain_text("<b>成员</b>")
    assert not page.locator("#members-list b").count()
    page.get_by_text("群设置", exact=True).click()
    expect(approval).to_be_enabled()
    expect(approval).to_be_checked()
    assert page.evaluate("window.permissionWrites") == 1


def test_contact_tabs_round_trip(page):
    page.set_viewport_size({"width": 1280, "height": 800})
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const original = window.AstrBotPluginView.apiPost;
      const contact = {username:"wxid_alice",displayName:"小林",alias:"",relation:"friend",
                       labels:[],revision:"v",versioned:true,remark:"",starred:false,blocked:false,
                       profile:{signature:'保持热爱 <img id="sig">'},
                       privacy:{chatsOnly:false,hideMyPosts:false,hideTheirPosts:false}};
      const labels = [];
      window.AstrBotPluginView.apiPost = async (endpoint,args)=>{
        if(endpoint==="connection/profile" && args.action==="cover"){
          const canvas = document.createElement("canvas");
          canvas.width = 1000;
          return {image:canvas.toDataURL()};
        }
        if(endpoint==="connection/profile")return {profile:{nickname:"小北",cover:{available:true}},
            editable:true,contactScope:"scope",locations:{items:[],enabled:true}};
        if(endpoint!=="connection/contacts") return original(endpoint,args);
        if(args.scope!=="scope")throw Error();
        if(args.action==="avatars")return {images:args.targets.map(id=>
          id==="wxid_alice"?document.createElement("canvas").toDataURL():null)};
        if(args.action==="list"){
          const hidden = args.search && contact.remark && contact.remark!==args.search;
          return {items:hidden?[]:[contact],editable:true};
        }
        if(args.action==="detail")return {contact,editable:true};
        if(args.action==="remark")contact.remark=args.value;
        if(args.action==="labels" || args.action==="sync_labels")
          return {items:labels,editable:true,revision:"rev"};
        if(args.action==="create_label")labels.push({id:1,name:args.value});
        if(args.action==="search")return {displayName:args.value,handle:"h"};
        if(args.action==="send_request")window.greeting=args.value;
        if(args.action==="request_detail")return {request:{displayName:"小林",
          history:[{direction:"outgoing", message:window.greeting}]}};
        if(args.action==="requests")return {editable:true,items:window.greeting?[{
          displayName:"小林",
          message:window.greeting,requestId:"id"}]:[]};
        return {status:"accepted"};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    expect(page.locator("#profile-content > .profile-card")).to_have_css("border-radius", "14px")
    expect(page.locator("#account-manager")).to_have_css("border-radius", "14px")
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 800})
        page.click('[data-account-tab="profile"]')
        profile_xs = page.evaluate("""() => [
          '#profile-avatar', '#account-tabs button:first-child', '#personal-pane > section h2'
        ].map(sel => Math.round(document.querySelector(sel).getBoundingClientRect().x))""")
        page.click('[data-account-tab="contacts"]')
        expect(page.locator("#contacts-pane .contact-person .contact-avatar")).to_be_visible()
        contacts_metrics = page.evaluate("""() => ({
          xs: [
            '#profile-avatar', '#account-tabs button:first-child',
            '#contacts-pane input[type=search]', '#contacts-pane .contact-person .contact-avatar'
          ].map(sel => Math.round(document.querySelector(sel).getBoundingClientRect().x)),
          heights: [
            '#contacts-pane .contact-bar input[type=search]',
            '#contacts-pane .contact-bar select',
            '#contacts-pane .contact-bar .btn'
          ].map(sel => Math.round(document.querySelector(sel).getBoundingClientRect().height))
        })""")
        assert len(set(profile_xs + contacts_metrics["xs"])) == 1
        assert set(contacts_metrics["heights"]) == {36}
    page.set_viewport_size({"width": 1280, "height": 800})
    literal = '<b id="x">"明"</b>'
    page.locator('[data-account-tab="contacts"]').click(timeout=2000)
    cover = page.locator("#view-cover")
    expect(cover.locator("img")).to_be_visible()
    assert cover.locator("img").bounding_box()["width"] <= cover.bounding_box()["width"]
    cover.click(position={"x": 30, "y": 10}, timeout=2000)
    expect(page.locator("#profile-dialog img")).to_be_visible()
    page.keyboard.press("Escape")
    pane = page.locator("#contacts-pane")
    expect(pane.locator(".contact-avatar img")).to_be_visible()
    pane.get_by_placeholder("搜索昵称、备注、微信号或标签").fill(literal)
    pane.get_by_text("小林", exact=True).click()
    expect(pane.locator("input[type=search]")).to_have_value(literal)
    expect(page.locator("#x")).to_have_count(0)
    drawer = page.locator("#contact-drawer")
    expect(drawer).to_be_visible()
    expect(drawer.locator(".contact-identity")).to_contain_text('保持热爱 <img id="sig">')
    expect(page.locator("#sig")).to_have_count(0)
    expect(drawer.locator(".contact-field > span:first-child", has_text="签名")).to_have_count(0)
    expect(
        drawer.locator(".contact-field").filter(
            has=page.locator("span:first-child", has_text="微信号")
        )
    ).to_contain_text("未提供")
    for width, height in ((1280, 800), (320, 640)):
        page.set_viewport_size({"width": width, "height": height})
        box = drawer.bounding_box()
        assert box["x"] + box["width"] == width and box["height"] == height
        assert drawer.evaluate(
            "el => parseFloat(getComputedStyle(el).padding) > 0 && el.scrollWidth <= el.clientWidth"
        )
        assert drawer.locator("[role=status]").bounding_box()["height"] == 0
        expect(drawer).to_have_css("border-radius", "0px")
        if width == 320:
            assert box["x"] == 0
        expect(drawer.get_by_role("button", name="同步资料")).to_have_count(0)
        for name in ("关闭", "复制联系人 ID", "修改备注", "编辑标签", "设为星标"):
            icon = drawer.get_by_role("button", name=name, exact=True)
            expect(icon.locator("svg")).to_be_visible()
            expect(icon).to_have_text("")
        assert drawer.locator(".contact-field").evaluate_all("""rows => rows.every(row => {
          const box = row.getBoundingClientRect();
          return box.height === 46 && [...row.children].every(child => {
            const rect = child.getBoundingClientRect();
            return Math.abs(rect.top + rect.height/2 - box.top - box.height/2) <= 1;
          });
        })""")
        buttons = [
            drawer.get_by_role("button", name=name).bounding_box()
            for name in ("朋友权限", "加入黑名单", "删除好友")
        ]
        for left, right in zip(buttons, buttons[1:]):
            assert right["x"] >= left["x"] + left["width"] + 8 or (
                right["y"] >= left["y"] + left["height"] + 8
            )
    page.set_viewport_size({"width": 1280, "height": 800})
    box = drawer.bounding_box()
    page.mouse.click(box["x"] + 6, box["y"] + 6)
    expect(drawer).to_be_visible()
    page.mouse.click(20, 100)
    expect(drawer).not_to_be_visible()
    pane.get_by_text("小林", exact=True).click()
    expect(drawer).to_be_visible()
    drawer.get_by_role("button", name="修改备注").click()
    dialog = page.locator("#contact-editor")
    expect(dialog).to_have_css("display", "block")
    expect(dialog).to_have_css("padding", "20px")
    dialog.locator("input").fill(literal)
    dialog.get_by_text("保存").click()
    expect(drawer).to_contain_text(literal)
    expect(page.locator("#x")).to_have_count(0)
    drawer.get_by_role("button", name="修改备注").click()
    expect(dialog.locator("input")).to_have_value(literal)
    dialog.locator("input").fill("新备注")
    dialog.get_by_text("保存").click()
    expect(drawer).to_contain_text("新备注")
    page.keyboard.press("Escape")
    expect(pane.locator(".contact-entry")).to_have_count(0, timeout=1200)
    toast = page.locator("#panel-toast")
    pane.get_by_role("button", name="刷新列表").click()
    expect(toast).to_contain_text("联系人列表已刷新")
    page.click('[data-account-tab="labels"]')
    pane.get_by_role("button", name="同步标签").click()
    expect(toast).to_contain_text("标签已同步")
    pane.get_by_text("新建标签").click()
    dialog.locator("input").fill("标签；二")
    dialog.get_by_text("保存").click()
    expect(dialog).to_contain_text("分隔符")
    dialog.locator("input").fill(literal)
    dialog.get_by_text("保存").click()
    expect(pane).to_contain_text(literal)
    expect(page.locator("#x")).to_have_count(0)
    pane.get_by_text("重命名").click()
    expect(dialog.locator("input")).to_have_value(literal)
    dialog.get_by_text("保存").click()
    expect(dialog).to_contain_text("已存在")
    page.keyboard.press("Escape")
    page.click('[data-account-tab="requests"]')
    pane.get_by_role("button", name="刷新", exact=True).click()
    expect(toast).to_contain_text("好友申请已刷新")
    pane.get_by_text("添加好友").click()
    dialog.get_by_placeholder("确切微信号或企微 ID").fill(literal)
    dialog.get_by_text("搜索").click()
    expect(dialog).to_contain_text(literal)
    expect(page.locator("#x")).to_have_count(0)
    dialog.locator("textarea").fill(literal)
    dialog.get_by_text("发送申请").click()
    expect(pane).to_contain_text(literal)
    expect(page.locator("#x")).to_have_count(0)
    pane.get_by_text("详情").click()
    expect(dialog).to_contain_text(literal)
    expect(page.locator("#x")).to_have_count(0)
    page.keyboard.press("Escape")
    page.click('[data-account-tab="profile"]')
    expect(page.locator("#add-location")).to_be_visible()
    expect(page.locator(".signature-generate")).to_be_visible()


def test_contact_avatar_cache_is_scoped_and_refreshable(page):
    page.set_viewport_size({"width": 1280, "height": 850})
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      const post = window.AstrBotPluginView.apiPost;
      window.avatarScopes = [];
      const contact = {username:"same", nickname:"小林", relation:"friend", starred:true,
        versioned:true, labels:[], revision:"v"};
      window.AstrBotPluginView.apiPost = async (path,args) => {
        if (path==="connection/profile") return {profile:{nickname:args.bot_id,cover:{}},
          contactScope:args.bot_id,editable:true};
        if (path!=="connection/contacts") return post(path,args);
        if (args.action==="list") return {items:[contact],editable:true};
        if (args.action==="labels") return {items:[]};
        if (args.action==="detail") return {contact};
        if (args.action==="avatars") {
          window.avatarScopes.push(args.scope);
          if (window.denied) return {images:[null], reasons:["请检查 read 和 media 权限。"]};
          const canvas = document.createElement("canvas");
          canvas.width = window.avatarScopes.length;
          return {images:args.targets.map(()=>canvas.toDataURL())};
        }
        return {};
      };
    }""")
    start_check(page)
    online = dict(health="online", state="connected", wechat_online=True)
    complete(page, online)
    page.click("#account-tab")
    page.click('[data-account-tab="contacts"]')
    pane = page.locator("#contacts-pane")
    avatar = pane.locator(".contact-avatar img")
    expect(avatar).to_be_visible()
    first = avatar.get_attribute("src")
    pane.get_by_label("分类").select_option("starred")
    pane.get_by_text("批量管理").click()
    pane.get_by_text("全选本页").click()
    pane.get_by_text("退出批量").click()
    pane.locator(".contact-person").click()
    expect(page.locator("#contact-drawer .contact-avatar img")).to_be_visible()
    assert page.evaluate("window.avatarScopes") == ["native-1"]
    page.keyboard.press("Escape")
    pane.get_by_text("刷新列表").click()
    expect(avatar).to_be_visible()
    expect(avatar).not_to_have_attribute("src", first)
    page.select_option("#robot-select", "native-2")
    page.wait_for_function("window.pendingChecks.length === 2", timeout=2500)
    complete(page, online, 1)
    expect(avatar).to_be_visible()
    assert page.evaluate("window.avatarScopes") == ["native-1", "native-1", "native-2"]
    page.evaluate("window.denied=true")
    pane.get_by_text("刷新列表").click()
    expect(pane.locator(".contact-avatar")).to_have_attribute(
        "title", "请检查 read 和 media 权限。", timeout=2000
    )
    pane.locator(".contact-person").click()
    expect(page.locator("#contact-drawer")).to_contain_text("read 和 media 权限")


def test_contacts_batch_and_late_account_response(page):
    page.set_viewport_size({"width": 1280, "height": 850})
    open_view(page, [{"id": "native-1"}, {"id": "native-2"}])
    page.evaluate("""() => {
      const post=window.AstrBotPluginView.apiPost;
      window.changes=[];
      window.AstrBotPluginView.apiPost=async(path,args)=>{
        if(path==='connection/profile')return {profile:{nickname:args.bot_id,cover:{}},
          contactScope:args.bot_id,editable:true};
        if(path!=='connection/contacts')return post(path,args);
        if(args.action==='labels')return {items:[{id:5,name:"客户"}],editable:true};
        if(args.action==='requests')return new Promise(resolve=>{window.late=resolve;});
        if(args.action==='pending_count')return {pending:3};
        const user=username=>({username,relation:'friend',labels:[],
          versioned:true,revision:'r'+username});
        if(args.action==='list')return {editable:true,cursor:args.cursor?"":"page2",
          items:(args.cursor?["C"]:["A","B"]).map(user)};
        if(args.action==='detail')return {contact:{
          ...user(args.target),revision:"new-"+args.target}};
        if(args.action==='add_labels'){
          window.changes.push([args.target,args.revision,args.value]);
          if(args.target==="C")return {status:"needs_review"};
          return args.target==='A'||args.revision==="new-B"?{status:'accepted'}:
            {status:"failed",reason:'版本变化'};
        }
        return {};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    page.click('[data-account-tab="contacts"]')
    pane = page.locator("#contacts-pane")
    expect(page.locator("#account-tabs small")).to_have_text("3", timeout=1600)
    pane.get_by_text("加载更多").click()
    pane.get_by_text("批量管理").click()
    pane.get_by_text("全选本页").click()
    pane.get_by_text("添加标签").click()
    dialog = page.locator("#contact-editor")
    dialog.get_by_label("客户").check()
    dialog.get_by_text("保存").click()
    expect(dialog).to_contain_text("3 人")
    expect(dialog).to_contain_text("客户")
    assert not page.evaluate("window.changes")
    dialog.get_by_text("确认添加标签").click()
    expect(dialog).to_contain_text("版本变化")
    expect(dialog).to_contain_text("待核对")
    assert page.evaluate("window.changes") == [["A", "rA", [5]], ["B", "rB", [5]], ["C", "rC", [5]]]
    dialog.get_by_text("重试失败项").click()
    dialog.get_by_text("确认添加标签").click()
    expect(dialog).to_contain_text("B · 已受理")
    assert page.evaluate("window.changes.slice(3)") == [["B", "new-B", [5]]]
    page.keyboard.press("Escape")
    expect(pane.locator(".contact-entry")).to_have_count(3)
    page.click('[data-account-tab="requests"]')
    page.wait_for_function("!!window.late")
    page.select_option("#robot-select", "native-2")
    page.evaluate("""() => window.late({items:[{displayName:"old-account"}]})""")
    expect(pane).to_be_empty()
    expect(page.locator("#contact-editor")).to_be_empty()
    expect(page.locator("#contact-drawer")).to_be_empty()
    expect(page.locator('[data-account-tab="requests"]')).to_have_attribute("aria-pressed", "true")


def test_contacts_filters_ime_and_focus(page):
    page.set_default_timeout(2500)
    page.set_viewport_size({"width": 320, "height": 640})
    page.emulate_media(color_scheme="dark")
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const post=window.AstrBotPluginView.apiPost;
      const tag={id:5,name:"客户".repeat(18)};
      window.people=Array.from({length:20},(_,i)=>({username:"user"+i,nickname:"小林".repeat(100),starred:true,
        relation:"friend",revision:"rev",versioned:true,privacy:{chatsOnly:false},labels:[tag]}));
      window.searches=[];
      window.AstrBotPluginView.apiPost=async(path,args)=>{
        if(path==="connection/profile")return {profile:{nickname:"小北",cover:{}},
          contactScope:"account",editable:true};
        if(path!=="connection/contacts")return post(path,args);
        if(args.action==="labels")return {items:[tag],editable:true};
        if(args.action==="list"){window.searches.push(args.search);
          return {items:window.people,editable:true};}
        const p=window.people.find(r=>r.username===args.target);
        if(args.action==="detail")return {contact:p,editable:true};
        if(args.action==="starred"){p.starred=false;return {status:"accepted"};}
        return {};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    page.click('[data-account-tab="labels"]')
    pane = page.locator("#contacts-pane")
    pane.get_by_text("查看成员").click()
    query = pane.locator('input[type="search"]')
    expect(query).to_be_visible()
    assert page.evaluate("window.searches[0]") == "客户" * 18
    query.fill("abcde")
    query.evaluate("el=>{window.originalQuery=el;el.setSelectionRange(1,4)}")
    page.wait_for_function("window.searches.includes('abcde')")
    assert query.evaluate(
        "el=>el===window.originalQuery && el.selectionStart===1 && el.selectionEnd===4"
    )
    query.dispatch_event("compositionstart")
    query.fill("新")
    page.wait_for_timeout(350)
    assert page.evaluate("window.searches.at(-1)") == "abcde"
    query.dispatch_event("compositionend")
    page.wait_for_function("window.searches.at(-1)==='新'")
    pane.get_by_label("分类").select_option("starred")
    entry = pane.locator(".contact-person").nth(12)
    entry.scroll_into_view_if_needed()
    assert page.evaluate("document.documentElement.scrollWidth<=320")
    entry.click()
    drawer = page.locator("#contact-drawer")
    expect(drawer.get_by_role("button", name="朋友权限")).to_have_count(0)
    page.keyboard.press("Escape")
    expect(entry).to_be_focused()
    assert entry.evaluate(
        "el=>el.getBoundingClientRect().top < innerHeight && el.getBoundingClientRect().bottom > 0"
    )
    entry.click()
    drawer.get_by_role("button", name="取消星标").click()
    expect(drawer.get_by_role("button", name="设为星标")).to_be_visible()
    page.keyboard.press("Escape")
    expect(query).to_be_focused()


def test_friend_request_secondary_line_and_relative_time(page):
    page.clock.install()
    page.set_viewport_size({"width": 1280, "height": 840})
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const post = window.AstrBotPluginView.apiPost;
      const now = Math.floor(Date.now()/1000);
      const message = '我是群聊“周末运动”的小雨 <img id="bad">' + '字'.repeat(90);
      window.AstrBotPluginView.apiPost = async (path,args) => {
        if (path==="connection/profile")
          return {profile:{nickname:"小北",cover:{}},contactScope:"s"};
        if (path!=="connection/contacts") return post(path,args);
        if (args.action!=="requests") return {};
        const items = args.direction==="outgoing" ? [{updatedAt:now-7200}] :
          [{friend:true,updatedAt:now-3*86400},{actionable:true,updatedAt:now-300},{}];
        return {editable:true,items:items.map((r,i)=>({...r,requestId:String(i),
          direction:args.direction,displayName:"小雨",message}))};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    page.click('[data-account-tab="requests"]')
    pane = page.locator("#contacts-pane")
    rows = pane.locator(".contact-entry")
    expect(rows).to_have_count(3)
    expect(rows.locator("time")).to_have_text(["3 天前", "5 分钟前"], timeout=1000)
    expect(rows.locator(".tag")).to_have_text(["已是好友", "待处理", "不可处理"])
    assert rows.locator("time").first.get_attribute("title")
    assert (
        len(set(rows.locator(".tag").evaluate_all("els=>els.map(el=>getComputedStyle(el).color)")))
        == 3
    )
    for width in (1280, 320):
        page.set_viewport_size({"width": width, "height": 840})
        assert rows.first.evaluate("""el=>{
          const p=el.querySelector("p"), tag=el.querySelector(".tag"), t=el.querySelector("time");
          const center=n=>n.getBoundingClientRect().top+n.getBoundingClientRect().height/2;
          return tag.getBoundingClientRect().top>=p.getBoundingClientRect().bottom
            && Math.abs(center(t)-center(tag))<1
            && p.scrollWidth>p.clientWidth && p.clientWidth>30 && p.title===p.textContent
            && getComputedStyle(p).color!==getComputedStyle(el.querySelector("b")).color
            && el.scrollWidth<=el.clientWidth && document.documentElement.scrollWidth<=innerWidth;
        }""")
    expect(pane.locator("#bad")).to_have_count(0)
    page.clock.fast_forward(60000)
    expect(rows.nth(1).locator("time")).to_have_text("6 分钟前", timeout=1000)
    pane.get_by_label("申请方向").select_option("outgoing")
    expect(rows.locator("time")).to_have_text("2 小时前")
    expect(rows.locator(".tag")).to_have_text("已发送")


def test_contact_after_acceptance_waits_for_sync_and_does_not_accept_twice(page):
    page.set_default_timeout(2000)
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const post=window.AstrBotPluginView.apiPost;
      window.accepted=0;
      window.synced=false;
      window.AstrBotPluginView.apiPost=async(path,args)=>{
        if(path==="connection/profile")return {profile:{nickname:"小北",cover:{}},contactScope:"s"};
        if(path!=="connection/contacts")return post(path,args);
        const r={requestId:"id",displayName:"小林",revision:"v",actionable:true};
        if(args.action==="pending_count")return {pending:1};
        if(args.action==="requests")return {items:[r],editable:true,cursor:args.cursor?"":"next"};
        if(args.action==="request_detail")return {editable:true,request:window.synced?
          {...r,friend:true,username:"wxid_a"}:r};
        if(args.action==="accept_request"){window.accepted++;return {status:"accepted"};}
        if(args.action==="detail")return {editable:true,contact:{username:args.target,
          versioned:true,
          revision:"v",labels:[],nickname:"小林",relation:"friend"}};
        if(args.action==="remark")return {status:"failed",reason:"版本已变化"};
        return {};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    expect(page.locator("#account-tabs small")).to_have_text("1")
    page.click('[data-account-tab="requests"]')
    pane = page.locator("#contacts-pane")
    pane.get_by_text("加载更多").click()
    expect(pane.locator(".contact-entry")).to_have_count(1)
    pane.get_by_text("接受", exact=True).click()
    editor = page.locator("#contact-editor")
    editor.get_by_text("确认接受").click()
    expect(editor).to_contain_text("设置备注和标签", timeout=1500)
    expect(pane.locator(".request-line .tag")).to_have_text("等待同步")
    editor.get_by_text("设置备注和标签", exact=True).click()
    expect(editor).to_contain_text("尚未同步")
    page.evaluate("window.synced=true")
    editor.get_by_text("设置备注和标签", exact=True).click()
    drawer = page.locator("#contact-drawer")
    expect(drawer).to_contain_text("wxid_a")
    expect(drawer.get_by_role("button", name="编辑标签")).to_be_visible()
    drawer.get_by_role("button", name="修改备注").click()
    editor.locator("input").fill("客户")
    editor.get_by_text("保存").click()
    expect(editor).to_contain_text("版本已变化")
    page.keyboard.press("Escape")
    page.keyboard.press("Escape")
    expect(pane.get_by_text("接受", exact=True)).to_have_count(0)
    pane.get_by_text("详情", exact=True).click()
    setup = editor.get_by_role("button", name="设置备注和标签")
    expect(setup).to_be_visible()
    page.evaluate("""() => {
      const post = window.AstrBotPluginView.apiPost;
      window.attempts = 0;
      window.AstrBotPluginView.apiPost = (path, args) => {
        if (args.action !== "request_detail") return post(path, args);
        window.attempts++;
        return new Promise((_, reject) => {
          window.failSetup = () => {
            window.AstrBotPluginView.apiPost = post;
            reject(Error("offline"));
          };
        });
      };
    }""")
    setup.evaluate("el=>{el.click();el.click()}")
    assert page.evaluate("window.attempts") == 1
    expect(setup).to_be_disabled()
    page.evaluate("window.failSetup()")
    expect(editor.get_by_role("status")).to_contain_text("请求未完成")
    expect(setup).to_be_enabled()
    setup.click()
    expect(drawer).to_contain_text("wxid_a")
    page.keyboard.press("Escape")
    pane.get_by_label("申请方向").select_option("outgoing")
    expect(page.locator("#account-tabs small")).to_have_text("1")
    assert page.evaluate("window.accepted") == 1


def test_contact_drawer_auto_syncs_after_edit(page):
    page.set_default_timeout(4000)
    open_view(page, [{"id": "native-1"}])
    page.evaluate("""() => {
      const post = window.AstrBotPluginView.apiPost;
      const tags = [{id: 5, name: "客户"}];
      let contact = {
        username: "wxid_a", nickname: "小林", relation: "friend",
        remark: "", labels: [], versioned: true, revision: "v1",
        remarkPending: false, privacyPending: false,
      };
      let pending = null;
      window.syncs = 0;
      window.AstrBotPluginView.apiPost = async (path, args) => {
        if (path === "connection/profile")
          return {profile: {nickname: "小北", cover: {}}, contactScope: "s", editable: true};
        if (path !== "connection/contacts") return post(path, args);
        if (args.action === "list") return {items: [{...contact}], editable: true};
        if (args.action === "labels") return {items: tags, editable: true};
        if (args.action === "detail") return {contact: {...contact}, editable: true};
        if (args.action === "remark") {
          pending = {remark: args.value};
          contact = {...contact, remarkPending: true, revision: "v2"};
          return {status: "accepted"};
        }
        if (args.action === "set_labels") {
          pending = {labels: tags.filter(t => args.value.includes(t.id))};
          contact = {...contact, privacyPending: true, revision: "v3"};
          return {status: "accepted"};
        }
        if (args.action === "sync") {
          window.syncs++;
          contact = {
            ...contact, ...pending,
            remarkPending: false, privacyPending: false,
            revision: "synced-" + window.syncs,
          };
          pending = null;
          return {contact: {...contact}, editable: true};
        }
        return {};
      };
    }""")
    start_check(page)
    complete(page, dict(health="online", state="connected", wechat_online=True))
    page.click("#account-tab")
    page.click('[data-account-tab="contacts"]')
    pane = page.locator("#contacts-pane")
    drawer = page.locator("#contact-drawer")
    editor = page.locator("#contact-editor")

    pane.get_by_text("小林", exact=True).click()
    drawer.get_by_role("button", name="修改备注").click()
    editor.locator("input").fill("重要客户")
    editor.get_by_text("保存").click()
    expect(drawer.locator(".contact-identity h3")).to_have_text("重要客户")
    expect(pane.locator(".contact-person")).to_contain_text("重要客户")
    expect(drawer.get_by_role("button", name="修改备注")).to_be_visible()
    assert page.evaluate("window.syncs") == 1

    drawer.get_by_role("button", name="编辑标签").click()
    editor.get_by_label("客户").check()
    editor.get_by_text("保存").click()
    expect(drawer).to_contain_text("客户")
    expect(pane.locator(".contact-person .tag")).to_have_text("客户")
    expect(drawer.get_by_role("button", name="编辑标签")).to_be_visible()
    assert page.evaluate("window.syncs") == 2
