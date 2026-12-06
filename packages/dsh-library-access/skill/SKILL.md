---
name: library-access
description: 通过用户所在机构的校外访问路线（CARSI/Shibboleth/OpenAthens 联邦认证、WebVPN/EZproxy 代理）获取付费文献全文，并把任意新机构接入为一份 profile 的通用方法。
whenToUse: 需要下载付费文献的 PDF；library_* 工具返回 not-found、needs-login、login-failed、needs-human、paywalled 或 failed；用户想让插件支持一所新的学校或机构图书馆。
---

# 通过机构图书馆获取文献全文

这套方法与具体学校无关：学校之间的差别全部写在一份 **profile**（JSON）里，工具只按 profile 行事。华师（`scnu`）是内置的第一份 profile。

## 1. 取全文的决策梯

1. **确定文献**：优先用 DOI。只有标题时，`library_fetch(title=…)` 会在 Crossref 和 OpenAlex 中检索，只有标题足够吻合、且只对应一篇文献时才下载；否则返回 `not-found` 和候选列表。直接给 PDF 链接时会先原样下载。
2. **开放获取优先**：`library_fetch` 会先试 arXiv、OpenAlex 的开放获取链接和出版社的 `citation_pdf_url`。免费能拿到就不走登录。
3. **机构路线**：`route=auto` 按 profile 中 `routes` 的顺序依次尝试；用户指定路线时只走那一条。每条路线需要登录时，会用用户已保存的账号自动登录。
4. **看状态再行动**：一次只取一篇。对非 `downloaded` 的状态按下表处理，不要原样重复调用。

## 2. 状态与应对

| status | 含义 | 应对 |
|---|---|---|
| `downloaded` | 已保存到 `references/` | 把文件路径告诉用户。 |
| `not-found` | 标题少于三个词（`too-short`）、对应多篇不同文献（`ambiguous`），或没有足够吻合的标题（`no-match`）；返回里有候选列表，`unavailableSources` 列出这次没能检索的数据源 | 把候选给用户确认，或改用 DOI、更完整的标题。不要自己挑一篇再取。 |
| `needs-login` | 没有保存账号，或页面上没有可自动填写的登录表单 | 先调 `library_setup`。如果没有保存账号，把返回的 `credentialCommand` 原样交给用户，请用户在终端运行；录入后再取。也可以调 `library_login`，让用户在窗口里手动登录。 |
| `login-failed` | 保存的账号被登录页拒绝，该路线 15 分钟内不再自动尝试 | 请用户检查账号后在终端重新录入（重新录入会解除暂停），或调 `library_login` 让用户手动登录。 |
| `needs-human` | 遇到验证码、滑块、二次验证，或出版社的人机验证 | 告诉用户窗口已置前，请用户在窗口里完成，然后再调用一次。 |
| `paywalled` | 已登录，但机构没有该资源的权限，或页面上没有 PDF 入口 | 如实告诉用户。可以换一条路线试，或建议走馆际互借、文献传递。 |
| `failed` | 路线打不开（网络错误、页面加载超时等）；`route=auto` 时仍会继续尝试下一条路线，每条的结果在 `attempts` 里 | 告诉用户是哪条路线、什么错误。多半是网络问题（例如不在能访问校园网的环境），不要反复重试。 |

**绝不**在对话里索要、复述或记录密码。账号只能由用户自己在终端里用 `credentialCommand` 录入，保存在 Windows 凭据管理器中。

## 3. 接入一所新机构

目标是写出一份 profile，放到 `library_setup` 报告的 `profileDir` 中（`<DSH_HOME>/storages/dsh-library-access/institutions/<id>.json`）。与内置 profile 同 id 的文件会覆盖内置的那份。

### 3.1 找到路线并判断类型

1. 用 `library_open` 打开该校图书馆主页，找到"校外访问""远程访问"或"Off-campus access"说明页。
2. 判断每条路线的类型：
   - **federated（联邦认证）**：CARSI、Shibboleth、OpenAthens。在出版社页面点"机构登录"或"Access through your institution"，选择学校后跳到学校的统一认证。CARSI 的登录入口形如 `https://ds.carsi.edu.cn/Shibboleth.sso/Login?entityID=<学校 IdP 的 entityID>&target=…`；entityID 可以在 CARSI 资源页选择学校后，从地址栏读出。
   - **proxy（代理）**：WebVPN、EZproxy。登录门户之后，出版社的地址会被改写到学校的网关主机上。
3. 对 proxy 路线：登录门户后，用 `library_open` 打开一个数据库入口，记录改写前后的地址，归纳成模板（见 3.3）。

### 3.2 记录登录信息

对每条路线，用 `library_open` 打开登录入口，再用 `library_state` 观察页面：

- `loginUrl`：未登录时会落到登录表单、已登录时会直接越过表单的地址。
- `loggedIn`：登录完成后页面的特征。只有同时满足以下三条才算已登录：`urlIncludes` 中的字符串全部出现在地址里；`urlExcludes` 中的字符串都不出现在地址里；`textExcludes` 中的字符串都不出现在页面文字里。
- `form.hosts`：显示账号密码表单的主机名，只填学校自己的认证主机。只有 https 且主机在这个列表里的页面才会被自动填入密码。
- `form.username` / `form.password` / `form.submit`（可选）：CSS 选择器。默认会自动识别密码框、密码框前面最近的文本框，以及"登录"按钮（找不到按钮时按回车提交）。只有自动识别失败时才需要填写。

### 3.3 代理改写模板

`rewrite` 可用的占位符：`{scheme}`、`{host}`、`{host_dash}`（主机名里的点换成横线）、`{path_query}`（路径加查询串）、`{url}`、`{url_encoded}`。`proxyHost` 是网关的主机名，用来识别已经改写过的地址。

| 网关类型 | `rewrite` 示例 | `proxyHost` |
|---|---|---|
| 深信服式 WebVPN（华师） | `{scheme}://{host_dash}-s.libvpn.scnu.edu.cn:20080{path_query}` | `libvpn.scnu.edu.cn` |
| EZproxy 前缀式 | `https://login.ezproxy.example.edu/login?url={url}` | `ezproxy.example.edu` |
| EZproxy 主机式 | `https://{host_dash}.ezproxy.example.edu{path_query}` | `ezproxy.example.edu` |

网瑞达 WebVPN（wrdvpn）这类把主机名加密后放进路径的网关，无法用模板表达。对这类网关，目前只能用 `library_open` 手动点进数据库，插件不会自动改写地址。

### 3.4 写 profile 并验证

下面是一份 EZproxy 路线的示意 profile（主机名请按实测替换）：

```json
{
  "id": "example-u",
  "name": "Example University",
  "searchName": "Example University",
  "home": "https://library.example.edu/",
  "routes": [
    {
      "id": "ezproxy",
      "kind": "proxy",
      "loginUrl": "https://login.ezproxy.example.edu/login",
      "rewrite": "https://login.ezproxy.example.edu/login?url={url}",
      "proxyHost": "ezproxy.example.edu",
      "loggedIn": { "urlExcludes": ["/login"] },
      "form": { "hosts": ["login.ezproxy.example.edu", "sso.example.edu"] }
    }
  ]
}
```

华师的完整 profile 是插件目录下的 `institutions/scnu.json`，同时包含一条 federated 路线和一条 proxy 路线，可作为对照。`searchName` 是学校在出版社机构搜索框里的英文名。

验证步骤：

1. 调用 `library_setup`，确认新机构出现在 `institutions` 中，且不在 `invalidProfiles` 里。
2. 请用户在终端运行 `credentialCommand`，把其中的 `<institution>` 换成新机构的 id，录入账号。
3. 调用 `library_login(institution=<id>, route=<路线>)`，确认 `loggedIn` 为 true，且 `autofill` 为 `submitted` 或 `already`。
4. 用一篇该校确定有权限的 DOI 调用 `library_fetch(institution=<id>, route=<路线>)`，确认结果为 `downloaded`。
5. 结果不对时，按 `library_state` 看到的实际地址修正 `loggedIn`、`form.hosts` 或 `rewrite`，再重复第 3、4 步。

出版社一侧的机构登录目前内置 IEEE（SeamlessAccess）和 Springer（WAYF）两家，用 profile 中的 `searchName` 搜索学校。其他出版社如果在 federated 路线下停在付费墙，会返回 `paywalled`。

## 4. 边界

- 仅限用户本人在其机构授权范围内的学术使用。一次一篇，不批量下载，不镜像，不分发。
- 不绕过付费墙；不识别、不破解验证码、滑块或人机验证，这些一律交还给用户。
- 密码只保存在 Windows 凭据管理器中，由用户在终端录入。工具参数、返回值和日志里都不会出现密码。

华师两条路线的实测记录见插件目录下的 `docs/DESIGN.md`。
