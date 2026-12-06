# Ruiming's dsh plugins

一个仓库收录四个 DeepSeek Harness 插件。每个包各自独立、可单独安装；仓库只负责集中源码、测试与发布。

| 包 | 作用 | 运行环境 |
|---|---|---|
| [`dsh-turn-notify`](packages/dsh-turn-notify) | 需要你介入（审批、提问、计划审阅）或轮次结束时弹 Windows 通知，设置里可按类型开关。 | Windows |
| [`dsh-better-at`](packages/dsh-better-at) | DSH Web 输入框 `@` 的自定义搜索范围：缓存文件/会话索引，过滤归档与陈旧会话、限定子智能体、平铺/树形路径，保留原生 mention 插入。 | DSH Web |
| [`dsh-session-delete`](packages/dsh-session-delete) | 会话菜单里的**删除会话**：把存储日志移入 `session-trash`，并通过工作区 registry 把会话从工作区、归档和置顶中移除。 | DSH Web / Desktop |
| [`dsh-scnu-access`](packages/dsh-scnu-access) | 华师图书馆校外访问：一个常驻可见 Chrome，CARSI 与 WebVPN 两条路线，登录/人机验证明确交还给人。 | Windows + Chrome + Python 3.12 + Playwright |

## 安装

前置条件：DeepSeek Harness `0.2.2-rc.5` 或更高。安装后重启 GUI。

```powershell
# Windows 轮次通知
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-turn-notify-v1.0.0/dsh-turn-notify-1.0.0.tgz

# 自定义 @ 搜索范围
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-better-at-v0.3.0/dsh-better-at-0.3.0.tgz

# 删除会话菜单项
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-session-delete-v1.1.0/dsh-session-delete-1.1.0.tgz

# 华师图书馆全文访问
dsh plugin --profile <profile> add https://github.com/Ruiming-cn/ruiming-dsh-plugins/releases/download/dsh-scnu-access-v0.1.1/dsh-scnu-access-0.1.1.tgz
```

也可以从本地检出安装：把 `dsh plugin add` 指向包目录，例如 `packages/dsh-better-at`。DSH GUI 的“插件”页同样可以安装这些目录。

`dsh-scnu-access` 还需要可见的 Chrome、装好 Playwright 的系统 Python 3.12，以及用于 CARSI/WebVPN 的华师账号。插件不读取、不保存密码；登录和人机验证都交还给人。

## 目录

```
packages/
├─ dsh-turn-notify/      TypeScript host + client；lib/ 已提交
├─ dsh-better-at/        TypeScript host Remote + client；lib/ 已提交
├─ dsh-session-delete/   Host 路由 + client 菜单项
└─ dsh-scnu-access/      Host 工具 + Python/Playwright 运行器
```

每个包自带 `package.json`、`package-lock.json`、测试与 README。它们故意不做 workspace：各自安装、各自构建。

## 开发

```powershell
cd packages/<package>
npm ci
npm run check
```

`npm run check` 是各包自己的检查（构建、类型检查、测试）。两个 TypeScript 包提交 `lib/`，CI 会在重新构建后产生差异时报错。

CI 在 Node.js 24 上按包跑 matrix。SCNU 包的 Python 部分只做语法检查；真实取全文需要 Windows。

## 发布

发布由标签驱动，每个包一个标签：`<package>-v<version>`（例如 `dsh-better-at-v0.3.0`）。推送标签后会构建、检查、打包该包，并创建附带 tarball 的 GitHub release。详见 [RELEASING.md](RELEASING.md)。

## 许可证

[MIT](LICENSE)。

## 来源

`dsh-turn-notify` 与 `dsh-better-at` 连同完整提交历史从原独立仓库导入；`dsh-session-delete` 与 `dsh-scnu-access` 在本机开发，历史从本仓库开始。四个插件都以本仓库为准。
