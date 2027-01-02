# Oceanus

[English](README.md) · 简体中文 · [复算示例](#复算示例) · [本地启动](#本地启动) · [Python 客户端](client/README.md) · [架构](docs/architecture.md)

Oceanus 是一个单机数据平台，供分析师在授权范围内**跑只读 SQL、分析指标变化、核对计算依据**。PostgreSQL、MySQL 和 Apache Doris 共用一个查询网关。打开分析报告，就能查看支撑结论的 SQL 和计算记录。

**广告收入为什么下降了 10%？** 在下面这个只有 6 行数据的例子里，收入从 10,000 美元降到 9,000 美元。美国市场的 AppLovin 少了 670 美元，占总降幅的 67%。这个分组两天的展示量都是 10 万次，每千次展示收入（eCPM）从 25 美元降到了 18.30 美元。

<picture>
  <source media="(prefers-reduced-motion: reduce)" srcset="docs/images/oceanus-zh-CN.png">
  <img src="docs/images/oceanus-zh-CN.gif" alt="Oceanus 在贡献图与表格之间切换。美国 AppLovin、德国 AdMob 和日本 Unity 分别占总降幅的 67%、30% 和 3%。">
</picture>

*录制使用 Oceanus 实际前端，示例数据由模拟 API 提供。[查看静态图](docs/images/oceanus-zh-CN.png)*

## 复算示例

准备 [uv](https://docs.astral.sh/uv/) 和 Python 3.11，在仓库根目录用 PowerShell 或 Bash 运行下面两条命令。示例只用本地文件和分析模块，无需数据库、Docker 或模型密钥。首次运行时 uv 可能需要下载 Python 和锁定的依赖。

```sh
uv run --project backend --frozen python scripts/demo_generate.py --scenario canonical_67 --output-dir runtime/quickstart
uv run --project backend --frozen python scripts/demo_verify.py --output-dir runtime/quickstart
```

校验脚本从 CSV 复算两期总额和分组变化。用美国 AppLovin 的变化量（−670）除以总变化量（−1,000），就得到图里的 **67%**。终端应显示 `net decline share is 0.67` 和 `demo-verify: all checks passed`。[分析模块测试](backend/tests/unit/test_analysis_kernel.py)还会直接检查贡献占比和 eCPM 效应。重复验证只需执行第二条命令。

## 本地启动

全新部署需要 Docker 和 Compose v2，Windows 建议使用 Docker Desktop 的 WSL2 后端。核心服务的预检标准为 6 GiB 内存、20 GiB 可用磁盘。前端由 Docker 构建，宿主机可以不装 Node.js。

**Windows PowerShell**

```powershell
.\scripts\dev.ps1 setup-secrets
.\scripts\dev.ps1 doctor
.\scripts\dev.ps1 up-core
.\scripts\dev.ps1 migrate
.\scripts\dev.ps1 bootstrap
```

**Linux 或 WSL2**

```bash
make setup-secrets && make doctor
make up-core && make migrate && make bootstrap
```

1. 新仓库直接运行 `setup-secrets`。提前把 `.env.example` 复制成 `.env` 会让密码占位符原样保留。启动服务前先查看 `doctor` 的检查结果。
2. 保存 `bootstrap` 首次打印的 `admin` 密码，在 [127.0.0.1:3000](http://127.0.0.1:3000) 登录。8000 端口提供 [API 文档](http://127.0.0.1:8000/api/v1/docs)和[就绪检查](http://127.0.0.1:8000/api/v1/health/ready)。
3. **首次登录时数据目录为空是正常的。** 按[第一条 PostgreSQL 查询](docs/runbook.md#first-postgresql-query)创建两张示例表、注册数据源并授权。预期结果为德国（DE）1,667 行、美国（US）833 行。这组 SQL 练习数据独立于上面的 6 行收入样例。

已有实例升级时，先迁移数据库再重启更新后的服务。详见[日常运维与升级](docs/runbook.md#2-everyday-operations)。

## 从查表到核对结论

| 要做的事 | Oceanus 如何处理 |
| --- | --- |
| 找数据 | 按数据源、命名空间和业务域筛选。接入 DataHub 后可查看元数据和血缘。管理员也需要数据集授权。 |
| 跑 SQL | API 校验单条 `SELECT` 或 `UNION` 并排队。Worker 再次校验权限和 SQL，按限额执行并记录审计事件。运行中的查询可以取消。 |
| 分析变化 | [指标定义](metadata/metrics)规定公式和可选维度。模型可以在限定的分析动作中做选择，平台负责编译 SQL，并用十进制运算计算变化、贡献度和驱动因素。 |
| 核对证据 | 报告关联查询和计算记录。查询结果文件默认保留 7 天。重新分析会按当前权限生成一份子报告，保留原报告。 |
| 批量操作 | [Python SDK 和 CLI](client/README.md) 通过相同的 HTTP API 查表、查血缘、读取结果。批量操作可先加 `--dry-run` 预览。 |

### 可选功能

- **多轮问数与技能**默认关闭，此时使用单次分析。在 `.env` 中设置 `AIND_CONVERSATIONAL_ASK_ENABLED=1`，重新创建应用容器后生效。首次初始化后可[发布内置技能](docs/runbook.md#22-the-conversational-ask-module)。界面语言在「个人设置」中切换。
- **模型接入**采用[环境模板](.env.example)里的 `openai-compatible` 配置。密钥仍为占位符时，系统会记录警告并使用确定性模板。希望明确禁用模型调用时，在启动前设置 `AIND_LLM_PROVIDER=fake`。参见[模型配置与诊断](docs/runbook.md#optional-model-access)。
- **更多引擎**可通过[完整部署](docs/runbook.md#full-profile-and-demo-data)启用。核心服务使用两个独立的 PostgreSQL 实例，完整部署增加 MySQL 和 Doris。DataHub 单独启动，[Spark/Hive](docs/runbook.md#spark--hive-shared-metastore-preview) 需要外部服务。

## 验证

```sh
uv run --project backend --frozen pytest backend/tests/unit backend/tests/security backend/tests/contract -m "not integration" -q
uv run --project backend --frozen pytest client/tests -q
```

客户端测试使用本地 HTTP 模拟服务，另有连接真实 API 的 SQL 和任务筛选验证。[前端检查和数据库测试注意事项](docs/runbook.md#3-running-the-test-suites) · [实测记录](docs/acceptance.md#2027-01-02-review-fixes) · [审查修复清单](docs/todo.md#2027-01-02-repository-review)

## 已知限制

- 查询结果被截断时，SQL 工作台可预览已有行，分析会停止。请缩小范围后重跑。驱动分解现在保留原筛选条件，受旧行为影响的历史报告需重新分析。贡献度无法单独证明业务因果关系。
- 部署范围为单机、本地回环地址。Spark 源端只读授权和开启认证的 DataHub 仍待验收。[验收记录](docs/acceptance.md)区分了历史模型评测和当前验证范围。
- 数据库集成与负载测试**会清空控制库中的表**，只能使用可丢弃的独立测试库。

[架构](docs/architecture.md) · [安全模型](docs/security.md) · [兼容性](docs/compatibility.md) · [运维手册](docs/runbook.md) · [待办事项](docs/todo.md)

## 许可

Copyright (c) 2026 Oceanus contributors.

除另有说明外，项目原创内容采用 [APACHE2.0NC-1.0](LICENSE)：这是基于 Apache 风格、排除 Anthropic, PBC 及相关方的自定义许可证。该许可证允许查看源码，但不符合 OSI 的开源定义。此前版本已按 Apache-2.0 授予的权利不受影响。许可证文本来自 [tacticodotai/apache2.0nc](https://github.com/tacticodotai/apache2.0nc)。

第三方组件（PostgreSQL、MySQL、Doris、DataHub，以及 `backend/uv.lock` 与 `frontend/package-lock.json` 中 pin 的依赖）各自保留其许可证。其中 [`infra/doris/docker-compose.official.yaml`](infra/doris/docker-compose.official.yaml) 保留原有的 Apache 许可声明；Apache-2.0 许可文本见 [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt)。
