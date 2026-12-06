# dsh-library-access

DeepSeek Harness 插件：通过**所在机构的校外访问路线**获取付费文献全文的通用方法。

- 每所机构写成一份 **profile**（JSON）。华南师范大学（`scnu`）内置，其他学校按同一格式接入。
- 账号密码**在终端里录入一次**，存进 Windows 凭据管理器；之后路线需要登录时自动填写。
- 全程使用一个**常驻、可见的 Chrome 窗口**；遇到验证码或人机验证时交还给人。

插件同时注册了一个名为 `library-access` 的 skill，内容就是这套方法论：取全文的决策梯、每种状态该怎么处理、如何接入一所新机构。全文见 [skill/SKILL.md](skill/SKILL.md)。

它的前身是只服务华师的 `dsh-scnu-access`。

## 工具

| 工具 | 作用 |
|---|---|
| `library_setup` | 列出机构 profile 与路线、已保存的账号（只显示用户名）、无效的 profile 文件、自定义 profile 目录，以及让用户在终端录入账号的命令。不打开浏览器。 |
| `library_open` | 在共享窗口里打开 URL，并回报标题、片段、是否验证页或付费墙。传入代理路线（例如 `route=vpn`）时，会先把 URL 改写到该代理。 |
| `library_state` | 只读取当前页状态，不导航。 |
| `library_login` | 把窗口置前并打开路线的登录页：有保存的账号就自动填写，验证码留给人，然后等待登录完成。 |
| `library_fetch` | 获取一篇文献的 PDF，存到 `references/`。给的链接本身是 PDF 时直接保存；否则先试开放获取，再按 profile 顺序走机构路线（`route=auto`），或只走指定路线。按标题检索时，只有能确定唯一一篇才下载。 |
| `library_stop` | 显式关闭共享窗口（只在用户要求时使用）。 |

`library_fetch` 返回的状态与应对：

| status | 应对 |
|---|---|
| `downloaded` | 完成。 |
| `not-found` | 按标题没能确定唯一的一篇文献（标题太短、多篇同名或没有足够吻合的）：返回里有候选列表，请改用 DOI 或更完整的标题。 |
| `needs-login` | 没有保存账号：按 `library_setup` 给出的命令在终端录入；或调 `library_login` 在窗口里手动登录。 |
| `login-failed` | 保存的账号被拒绝，该路线 15 分钟内不再自动尝试：重新录入账号，或手动登录。 |
| `needs-human` | 验证码、二次验证或出版社人机验证：在窗口里完成后再调用一次。 |
| `paywalled` | 机构没有该资源的权限，或页面上没有 PDF 入口。 |
| `failed` | 路线打不开（网络错误等）；`route=auto` 会继续尝试下一条，每条的结果都在 `attempts` 里。 |

## 在终端录入账号

调用一次 `library_setup`，它的 `credentialCommand` 字段会给出带绝对路径的完整命令。在 PowerShell 中运行，例如：

```powershell
& "C:\...\python.exe" "<插件目录>\lib\credentials.py" set scnu
```

命令会依次提示输入账号和密码，密码输入时不显示。其他子命令：

```powershell
& "C:\...\python.exe" "<插件目录>\lib\credentials.py" status
```

```powershell
& "C:\...\python.exe" "<插件目录>\lib\credentials.py" delete scnu
```

- 用 `set scnu --route vpn` 可以只给某条路线单独设一个账号；没有单独设置的路线使用机构通用账号。
- 账号保存在 Windows 凭据管理器中，名称为 `dsh-library-access/<机构>[/<路线>]`，可在"控制面板 → 凭据管理器 → Windows 凭据"中查看和删除。
- 密码只在 凭据管理器 → Python 进程 → 登录页输入框 之间传递，不会出现在工具参数、返回值或日志里。
- 只有 https 页面、且主机在 profile 的 `form.hosts` 白名单内时，才会自动填写账号密码。
- 登录页上有验证码或滑块时，账号密码照常填好，但由人完成验证并点击登录。
- 某条路线自动登录被拒绝后，15 分钟内不会再自动尝试，以免错误的密码把校园账号锁住。重新执行 `set` 会解除暂停。

## 接入一所新机构

在 `<DSH_HOME>/storages/dsh-library-access/institutions/` 下新建 `<id>.json`。与内置 profile 同 id 时，会覆盖内置的那份。

字段说明、两类路线（`federated` 与 `proxy`）、代理改写模板（深信服 WebVPN、EZproxy 前缀式、EZproxy 主机式）以及验证步骤，见 [skill/SKILL.md](skill/SKILL.md) 第 3 节。可以对照内置的 [institutions/scnu.json](institutions/scnu.json) 来写。

## 华师的两条路线

- **CARSI**：`lib.scnu.edu.cn/resource/entrance/` → CARSI 登录 → 华师统一认证（`sso.scnu.edu.cn`）。之后在各出版社做机构登录：IEEE 走 SeamlessAccess，Springer 走 `wayf.springernature.com`。
- **VPN**：`libvpn.scnu.edu.cn/portal/#!/login` 是独立的账号密码表单。登录后，出版社地址按"域名中的点换成横线 + `-s.libvpn.scnu.edu.cn:20080`"改写。

实测记录见 [docs/DESIGN.md](docs/DESIGN.md)。

## 安装

```powershell
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-library-access-v0.2.0/dsh-library-access-0.2.0.tgz
```

或从 monorepo 检出安装：

```powershell
dsh plugin --profile <profile> add D:\path\to\ruiming-dsh-plugins\packages\dsh-library-access
```

安装后重启 DSH。

运行要求：Windows、Chrome、系统 Python 3.12 + Playwright（`python -m pip install playwright`）。

环境变量：

| 变量 | 作用 |
|---|---|
| `LIBRARY_ACCESS_PYTHON` | 指定 Python 解释器。 |
| `LIBRARY_ACCESS_PORT` | 修改 CDP 端口（默认 9333）。 |
| `LIBRARY_ACCESS_INSTITUTION` | 设定默认机构。只配置了一家机构时可以不设。 |

### 从 dsh-scnu-access 迁移

1. 卸载 `dsh-scnu-access`，安装本插件。
2. 首次启动时，会自动从 `storages\dsh-scnu-access\state.json`（以及更早的 `dsh-scnu-library`）导入 Cookie。
3. 工具名由 `scnu_*` 改为 `library_*`。
4. 环境变量由 `SCNU_ACCESS_*` 改为 `LIBRARY_ACCESS_*`。

## 数据位置

```
%USERPROFILE%\.dsh\storages\dsh-library-access\browser\         专用 Chrome profile
%USERPROFILE%\.dsh\storages\dsh-library-access\state.json       Cookie
%USERPROFILE%\.dsh\storages\dsh-library-access\institutions\    自定义机构 profile
%USERPROFILE%\.dsh\storages\dsh-library-access\autologin\       自动登录被拒后的暂停标记
%USERPROFILE%\.dsh\storages\dsh-library-access\host.log         宿主日志
```

## 测试

```powershell
npm run check
```

```powershell
python -m unittest discover -s tests
```

Python 测试只用标准库。凭据测试会在 Windows 凭据管理器中写入一个临时条目，结束后删除；在非 Windows 系统上跳过。

## 边界

- 仅限本人在机构授权范围内的学术使用。一次一篇，不批量，不镜像，不分发。
- 不绕过付费墙；验证码一律交给人。
- 密码只由用户在终端录入，不经过对话。
