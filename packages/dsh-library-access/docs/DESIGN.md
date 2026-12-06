# 案例：华师实测

> 本文记录插件还叫 `dsh-scnu-access` 时的一次实测。插件已通用化为 `dsh-library-access`：下文提到的华师入口、登录判定和 VPN 改写规则，现在写在 `institutions/scnu.json` 中；通用方法见 `skill/SKILL.md`。
>
> 第 6 节里的"不自动填密码"已被取代：现在由用户在终端把账号存进 Windows 凭据管理器，插件只在 profile 允许的 https 登录页上填写；验证码仍然交给人。


2026-12-06 在本机（Windows + Chrome + DSH desktop profile）把华师图书馆两条
校外访问路径都跑通，同一篇 IEEE 论文两条路各下一份。下面是实测事实与由它推出的
设计，按"观察到什么 → 所以怎么设计"组织。

## 1. 入口只有两个按钮

`https://lib.scnu.edu.cn/resource/entrance/` 页面只有两条路，`links` 实测：

| 入口 | 地址 |
|---|---|
| CARSI | `https://ds.carsi.edu.cn/Shibboleth.sso/Login?entityID=https://idp.scnu.edu.cn/idp/shibboleth&target=...wxds` |
| VPN | `https://libvpn.scnu.edu.cn/portal/#!/login` |

两者都要一卡通账号；CARSI 还要求 IdP 属性是 `staff`/`student`。设计上把入口页
只当作"路线说明书"，不做解析——真正的目标永远是出版社页面，所以工具参数里
直接给 `route`，而不是让模型先点一遍图书馆页面。

## 2. CARSI：SSO 之外还有一层出版社机构登录

- 统一认证页面是 `sso.scnu.edu.cn/AccountService/user/login.html`，实测一次登录
  约 100 秒（人工输入）内完成，完成后落在 `ds.carsi.edu.cn/resource/resource.php`。
- IEEE 的机构登录不是"点了就完"：
  1. `a.inst-sign-in` 打开 `ngb-modal-window`；
  2. 弹层先显示 `Loading institutional login options...`，**SeamlessAccess 组件要
     约 10 秒才渲染出 `Access Through Your Institution`**；
  3. 搜索框是 `input[aria-label="Search for your Institution"]`，输入后要点
     `[role=option]` / 精确文本 `South China Normal University`；
  4. 返回文章页应出现 `Access provided by: South China Normal University`，
     此时 `stampPDF/getPDF.jsp?tp=&arnumber=<id>` 返回 `application/pdf`。

  旧实现（`dsh-scnu-library` v0.1）在这一步返回 `paywalled`，根因是它只在
  `citation_pdf_url` 和 `<a href>` 里找 PDF——IEEE 的 PDF 按钮是 JS，没有 href。
  新实现改为：`page.url` 里认 `ieeexplore.../document/<id>`，直接构造 stampPDF 地址。
- 弹层慢这件事必须写进代码：等待不足 10 秒，按钮根本不存在。设计里固定先等
  12 秒再点，而不是"等元素出现"（那是 Angular 里嵌 iframe 的时序，元素选择器
  在 iframe 加载前就已存在）。

## 3. VPN：独立的密码表单 + URL 改写 + 证书链

- `libvpn.scnu.edu.cn/portal/#!/login` 是深信服 WebVPN 的**本地表单**，用户名是
  一卡通号、密码是统一认证密码，**不跳 SSO**。所以 CARSI 的会话无法复用到 VPN，
  两条路必须各自维护登录态——这就是工具里 `route` 参数存在的第二个理由。
- 登录后，图书馆导航页已经被改写成
  `module-scnu-edu-cn-s.libvpn.scnu.edu.cn:20080`；点"数据库导航 → IEL"后，
  `访问地址` 的 `href` 原文仍是 `https://ieeexplore.ieee.org`，但点击会被门户
  JS 改写成 `ieeexplore-ieee-org-s.libvpn.scnu.edu.cn:20080/...`。
- 改写规则（实测归纳）：`host 的点换成横线` + `-s.libvpn.scnu.edu.cn:20080`，
  路径/查询原样保留。但**不能直接改写 doi.org**：`doi-org-s.libvpn...` 会转发到
  IEEE 却把 doi.org 留在地址栏，出版社规则全部失配。必须先 HTTP 跟随一次
  DOI 重定向拿到出版社 URL，再改写。
- VPN 网关的证书链在 Node/Playwright 的 request 栈里校验失败
  （`unable to verify the first certificate`），同一页面在 Chrome 里却正常。
  所以下载必须走**页面内 `fetch`**（用 Chrome 的 TLS 与 Cookie），不能用
  `context.request.get`。这是"两条路都能下"里最容易踩空的一处。

## 4. 会挡住人的两件事

- 出版社人机验证（Cloudflare / "Are you a robot?"）：ScienceDirect 首页直接
  403。设计上不重试、不识别，把窗口置前、等 90 秒、仍不过就返回 `needs-human`。
- 登录：返回 `needs-login`，由模型用选项卡片问人，人做完再调一次。

## 5. 由实测直接推出来的四条设计决策

1. **一个窗口**。插件进程启动时拉起 `host.py`（持久化 Chrome + CDP 9333），
   工具调用只 attach，不开关窗口。`host.py` 独占 profile 锁，避免 ProcessSingleton。
2. **路由是一等参数**。`route: carsi | vpn` 贯穿 open/login/fetch；`auto` 先 CARSI
   后 VPN。两条路线的登录态分别判定（CARSI 看 `ds.carsi.edu.cn` 非 /login；
   VPN 看门户是否还停在 `#!/login`）。
3. **状态化的人工交接**。返回值里 `needs-login` / `needs-human` 是正常状态，
   不是异常；异常只留给网络/参数错误，这样模型不会陷入"失败-重试"循环。
4. **会话迁移**。Chrome 不持久化 session cookie，而 SSO 会话常常正是 session
   cookie；`state.json` 保存并回灌，首次启动还会从旧插件目录导入一次，
   换插件不等于换登录。

## 6. 没有做（以及为什么）

- 不自动填密码：密码只在真实页面由人输入。
- 不批量：一次调用一篇，同域请求之间保留间隔。
- 不做知网/万方：它们的入口与权限模型不同，需要单独实测再谈。
- 不做 ScienceDirect 的自动过验证：那是站点风控，不属于图书馆权限问题。
