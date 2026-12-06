# dsh-scnu-access

Harness 插件：用一个**常驻的可见 Chrome 窗口**走华南师范大学图书馆的校外访问，
按 **CARSI** 或 **VPN** 两条路径取出版社全文，需要登录/人机验证时明确交还给人。

它替代的是"每次调用开一个浏览器、用完关掉"的做法——那会在屏幕上反复闪窗、
频繁和用户的其他窗口抢焦点，还会让专用 profile 反复加锁。

## 它做什么

| 工具 | 作用 |
|---|---|
| `scnu_browser_open` | 在共享窗口打开 URL 并回报标题、片段、是否验证页/付费墙；`route=vpn` 会把 URL 改写到 WebVPN 网关 |
| `scnu_browser_state` | 只读当前页状态，不导航 |
| `scnu_browser_login` | 把窗口置前并等待人工登录（CARSI 统一认证 / VPN 门户），返回 `loggedIn` |
| `scnu_library_fetch` | 取一篇文献 PDF 存到 `references/`：先开放获取，再按 `route` 走 CARSI/VPN |
| `scnu_browser_stop` | 显式关掉共享窗口（只在用户要求时用） |

## 两条路径的差别（实测）

- **CARSI**：`lib.scnu.edu.cn/resource/entrance/` → CARSI 登录 → SCNU 统一认证。
  之后逐出版社做机构登录（IEEE 走 SeamlessAccess，Springer 走
  `wayf.springernature.com`）。成功后页面出现
  `Access provided by: South China Normal University`。
- **VPN**：`libvpn.scnu.edu.cn/portal/#!/login` 是**独立的账号密码表单**，不跳 SSO。
  登录后图书馆站点被改写为 `*-s.libvpn.scnu.edu.cn:20080`，出版社 URL 同样按
  「域名点转横线 + 后缀」改写。

## 人的位置

插件不猜密码、不解除验证码。工具遇到这两件事时返回状态而不是重试：

```json
{ "status": "needs-login" }   // 会话过期 → 调 scnu_browser_login(route=...)
{ "status": "needs-human" }   // Cloudflare / 人机验证 → 让用户在窗口里点完
```

窗口全程开着，所以人做完之后直接再调一次工具即可，不需要重开浏览器。

## 安装

```powershell
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-scnu-access-v0.1.1/dsh-scnu-access-0.1.1.tgz
```

或从 monorepo 检出安装：

```powershell
dsh plugin --profile <profile> add D:\path\to\ruiming-dsh-plugins\packages\dsh-scnu-access
```

安装后重启 DSH。要求：Windows、Chrome、系统 Python 3.12 + Playwright（`python -m pip install playwright`）。
可用 `SCNU_ACCESS_PYTHON` 指定解释器，`SCNU_ACCESS_PORT` 改 CDP 端口（默认 9333）。

## 数据位置

```
%USERPROFILE%\.dsh\storages\dsh-scnu-access\browser\     专用 Chrome profile
%USERPROFILE%\.dsh\storages\dsh-scnu-access\state.json   Cookie（只留图书馆/出版社/OA 域）
%USERPROFILE%\.dsh\storages\dsh-scnu-access\host.log     宿主日志
```

首次启动会从旧的 `storages\dsh-scnu-library\state.json` 导入一次 Cookie，避免重复登录。

## 边界

仅限本人学术使用；一次一篇、不批量、不镜像、不分发；不绕过付费墙；
不保存、不读取、不打印密码；验证码一律交给人。
