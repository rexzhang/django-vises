# AGENTS.md

本文件面向在本仓库工作的 AI 编码代理，说明项目结构、常用验证命令与维护约定。文档与新增或修改的注释使用中文，API、类名、命令与技术标识保留英文；Markdown 文档不使用粗体强调。

## 项目简介与结构

- `django_vises/`：库源码。当前文档重点覆盖 `django_vises/db/clickhouse.py`（ClickHouse 客户端）、`django_vises/db/redis_set.py`（Redis 集合）、`django_vises/db/redis_stream.py`（Redis Stream）与 `django_vises/django_settings/`（环境变量基类、数据库 URI 解析、模板上下文处理器）。
- `docs/`：库使用者中文文档，包含文档总览与当前覆盖模块的使用文档。
- `tests/`：测试；`examples/example_project/`：示例 Django 项目。
- `README.md`、`CHANGELOG.md`、`TODO`：仓库入口文档、版本变更说明与任务清单。

## 环境与验证命令

- Python >= 3.13，Django >= 5.2；依赖文件位于 `requirements.d/`。
- 测试：`.venv313/bin/python -m pytest -q`；Redis 相关测试需要本地 Redis 服务（>= 8.2）运行，CI 使用 Redis service。
- 类型检查：`.venv313/bin/python -m mypy`（strict 检查 `django_vises` 与 `examples`，测试目录不在检查范围）。
- 提交前 lint：用系统 `pre-commit run --files <改动文件>` 执行仓库配置的 hook；若 hook 自动改写文件，复查差异并循环重跑至全部通过。
- 文档校验：`tests/test_docs.py` 自动检查文档 UTF-8 读取、相对链接与 Python 代码块语法。

## 文档与源码注释约定

- 文档与新增或修改的注释使用中文；API、类名、命令与技术标识保留英文。既有注释仅在改动该处时转换为中文。
- 模块文档保持简洁，只写大致用法、最小范例与源码索引；字段、默认值、选项与错误语义等细节写在源码中文注释或 docstring 中。
- 当前文档覆盖 `ClickHouse`、`Redis set`、`Redis Stream`、`settings` 四个模块；后续改动触及这些模块时同步更新 `docs/` 对应页面与源码中文注释。其他模块仅在已有 `.md` 文档时整理，没有文档的模块待后续改到时再补。
- 文档使用纯 Markdown 与相对链接，不使用粗体强调；文档中的 Python 示例需保持完整可编译。

## CHANGELOG 与 TODO

- `CHANGELOG.md` 使用中文；条目追加到 `## Next`，版本 bump 时将 `## Next` 全部内容移入新版本段并保留空的 `## Next`；破坏性变更单列成组并置顶。
- `TODO` 使用 TaskPaper/Todo+ 纯文本格式；新增 TODO 条目需用户明确要求，完成已有条目时补充完成状态。

## 提交与发布

- 提交信息使用 Conventional Commits，类型词表为 `feat`、`fix`、`refactor`、`perf`、`docs`、`test`、`chore`、`build`、`ci`；破坏性变更使用 `!` 与 `BREAKING CHANGE:` footer，不加署名行。
- 版本号位于 `django_vises/__init__.py`；推送 `v*` tag 会触发 `.github/workflows/release-pypi.yaml` 发布到 PyPI，推送 tag 前需用户确认。
