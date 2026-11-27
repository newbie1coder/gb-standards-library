# 国标中文库 / GB Standards Library

Windows桌面工具：从[国家标准全文公开系统](https://openstd.samr.gov.cn/)采集中文目录、增量下载官方提供的PDF，并记录标准状态、版本变化和文件去向。

## 下载与运行

在[Releases](https://github.com/newbie1coder/gb-standards-library/releases)下载 `GBStandards-1.3.0-windows-x64.zip`，完整解压，双击 **GBStandards.exe**。不要单独移动EXE，也不要删除同目录的 `GBStandardsWorker.exe` 或 `_internal`。

- 无需安装Python；Windows x64。当前实测平台为Windows 11。
- 选择下载目录，点击“增量更新”。已有1.3.0标准库可直接选择原目录。
- “安全暂停”等待当前步骤结束；“续跑”继续原任务。
- 配置保存在 `%LOCALAPPDATA%\GBStandards\runtime\settings.json`，任务、账本和PDF保存在所选库目录。
- 程序未做代码签名；压缩包SHA256见Release附件。

## 功能

| 页面 | 内容 |
|---|---|
| 中文目录 | 检索标准、下载状态、打开PDF |
| 更新记录 | 新增、移出、版本变化候选 |
| 标准状态 | 当前台账及历次观测 |
| 文件分类 | 现行、即将实施、废止、待核验及移动预览 |
| 来源与设置 | 官方来源、快照路径、观测时间、下载选项 |
| 运行日志 | 任务进度与错误 |

只采集中文GB、GB/T、GB/Z的现行及即将实施目录。官网没有提供PDF的条目仍保留目录记录。目录移出不等于废止，出现新版也不会自动判定旧版废止；身份或状态冲突进入待核验。

状态历史与下载状态分开保存。面板显示本地观测，不代表实时官网状态。已有PDF不因更新自动删除或移动；已完成分类整理的库使用账本实际路径，后续新下载进入对应分类目录。

## 可追溯整理

移动必须先生成冻结计划，预检官方依据、文件身份及同名冲突。命令默认只预览，实际执行需要 `--execute`。同名文件不覆盖；未完成整理期间阻止下载。

```powershell
# 示例：将路径替换成自己的库
.\GBStandardsWorker.exe --worker movement.py plan --library 'D:\Standards' --directory 'D:\Standards\更新记录\整理计划'
.\GBStandardsWorker.exe --worker movement.py apply --plan 'D:\Standards\更新记录\整理计划\plan.json'
# 确认计划后追加 --execute；暂停后追加 --resume
# 回滚：将 apply 改为 rollback，并追加 --execute
```

仅支持Windows库内同卷移动，文件名不变。每批保留账本备份和追加式移动历史；回滚不会删除历史。历史废止库只积累已保存、后来明确确认废止的版本，不代表官网全部历史标准。

## 源码与构建

Python 3.13 x64，在仓库目录运行：

```powershell
.\build_exe.ps1
```

构建输出为 `dist\GBStandards\`，PyInstaller采用目录打包。依赖版本见 `requirements-build.txt`；若使用Conda，构建会优先采用其匹配DLL，避免其他软件同名DLL混入。

开发运行：安装 `requirements-build.txt` 后执行 `python -B dashboard.py`。源码默认目录可在面板更换；EXE默认使用文档目录下的 `GB_Chinese_Library`。

```powershell
python -B -m unittest discover -s tests -v
.\dist\GBStandards\GBStandardsWorker.exe --self-test '.\packaged-smoke-output'
```

自检目标目录必须尚不存在；只生成测试文件，不访问真实标准库。

## 版本与边界

1.3.0支持实际相对路径、暂停续跑、冲突保护与回滚。**分类整理后的库不要再交给1.2.0或更旧程序操作**；不要用旧数据库备份直接覆盖当前账本。

本发行包含程序，不包含标准PDF、个人账本、下载记录或本地历史证据。下载取决于官网服务与开放情况。TLS校验默认开启；来源与设置中的临时例外只作用于该官网域名。

## 许可证

本项目按 **AGPL-3.0-only** 发布，完整条款见[LICENSE](LICENSE)。第三方组件遵循各自许可证，详见[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)。本工具并非国家标准平台官方客户端。

