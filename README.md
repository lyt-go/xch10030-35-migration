# 文物修复保护档案系统

文物修复师、检测分析师和保护规划师共同管理可移动文物的检测评估、修复方案和预防性保护记录，核验修复效果后按年度汇总保护成果报告。

界面使用 Vue 3 + Vite + TypeScript，服务使用 FastAPI（Python）。
两边各自独立启动，前端 dev server 已关掉自动打开页面，启动后按终端打印的地址手工打开。

## 目录结构

```text
.
├── frontend/                 Vue 3 + Vite + TypeScript 前端
│   ├── src/views/WorkbenchView.vue|tsx  全部模块共享工作台
│   ├── src/data/modules.ts              18个业务模块配置
│   ├── src/api/              统一请求封装
│   └── vite.config.ts        dev server 配置（open: false）
├── backend/                  FastAPI（Python） 后端
│   ├── app/routers/resource.py  通用查询/导出/登记/动作接口
│   ├── app/routers/premium.py   保费迁移与年报经费复核接口
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/premium_parser.py     混填金额解析(元/万元/中文数字/外币)
│   ├── app/services/premium_migration.py  迁移凭据、报表、回滚、重算、追溯
│   ├── app/services/base.py     共享服务骨架
│   ├── app/store.py          内存数据仓库与示例数据
│   ├── scripts/demo_premium_migration.py  保费迁移全场景演示
│   └── tests/test_premium_migration.py    解析器与场景不变式测试
├── .gitignore
└── docker-compose.yml
```

## 启动

### 后端

```bash
cd backend
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
./run.sh
```

健康检查：`curl http://127.0.0.1:8000/api/health`

### 前端

```bash
cd frontend
npm ci
npm run dev
```

前端默认监听 `http://127.0.0.1:5173/`，dev server 不会自动打开浏览器，
需要自己访问。`/api` 由 vite 代理到后端 `http://127.0.0.1:8000`。

## 业务模块

| 模块 | 目录 | 业务对象 | 主要字段 |
| --- | --- | --- | --- |
| 文物登记 | `artifact_register` | 藏品档案 | 藏品编号、藏品名称、年代 |
| 病害评估 | `damage_assess` | 评估记录 | 关联藏品、病害类型、病害程度 |
| 材料分析 | `material_analysis` | 分析报告 | 分析样品、分析方法、成分结果 |
| 修复方案 | `restore_plan` | 方案文档 | 关联藏品、修复目标、修复工艺 |
| 修复实施 | `restore_process` | 实施记录 | 关联方案、操作步骤、使用材料 |
| 修复验收 | `restore_accept` | 验收记录 | 关联方案、验收项目、验收标准 |
| 环境监控 | `env_monitor` | 环境记录 | 监测区域、温度、湿度 |
| 虫霉防治 | `pest_control` | 防治记录 | 监测区域、虫害种类、霉变程度 |
| 展览筹划 | `exhibit_plan` | 展览项目 | 展览名称、展览主题、借展文物 |
| 外借管理 | `loan_out` | 借展档案 | 藏品编号、借用单位、借展项目 |
| 运输记录 | `transport_record` | 运输档案 | 运输任务、文物清单、运输方式 |
| 保险管理 | `insurance_policy` | 保单档案 | 关联文物、保险公司、保险金额 |
| 数字化项目 | `digitize_project` | 采集任务 | 关联藏品、采集方式、分辨率 |
| 技艺培训 | `skill_training` | 培训记录 | 培训主题、培训对象、培训讲师 |
| 学术成果 | `research_pub` | 研究成果 | 成果标题、研究领域、作者 |
| 年度报告 | `annual_report` | 保护年报 | 报告年份、保护项目、完成数量 |
| 设备校准 | `equipment_calib` | 计量档案 | 设备名称、设备型号、校准参数 |
| 标准管理 | `standard_reg` | 标准文献 | 标准编号、标准名称、发布机构 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。

## 保费迁移与年报经费复核

存量保单的保费金额是元、万元和文字混填格式（如 `12.5万元`、`8000元`、`贰万元整`、`3000美元`、
`约1.8万元`、遗留数值）。迁移流程把混填写法统一成**迁移凭据**，供年报经费复核消费：

- **解析保守**：格式足以确定币种和金额才解析；`约…`、`待报价`、裸数字、裸`万`、裸`$`
  等不足以确定币种或金额的写法保持「待人工确认」，留给人员核对，绝不猜测。
- **凭据即快照**：每张凭据冻结原写法、币种和当时采用的金额；核正（含迟到更正）和
  补进的真实账单只追加记录，不改原保单写法，也不改已归档凭据。
- **回滚有界**：报表回滚只清理本次编制的明细行，之后补进的真实账单一律保留。
- **可核实**：同一张报表的合计、采用明细、迁移凭据按同一币种、同期来源核实；
  审核发布后按历史来源（报表截止时点）重新核算，结果只追加核算记录；
  两期年报均可逐项追溯到原保单的原写法、币种和当时采用的金额。

接口前缀 `/api/premium`（注册在动态路由 `/api/{module}` 之前）：

| 方法与路径 | 说明 |
| --- | --- |
| `GET /parse?text=` | 试解析混填金额 |
| `POST /corrections` / `POST /bills` | 款项核正 / 补录真实账单 |
| `POST /migrations` | 执行迁移批次，落凭据 |
| `GET /vouchers` / `GET /bills/{id}/verify` | 凭据列表 / 账单全链核验 |
| `POST /reports` / `POST /reports/{id}/submit` | 编制报表 / 提交（`simulate_failure` 模拟失败） |
| `POST /reports/{id}/rollback` / `POST /reports/{id}/recalculate` | 回滚 / 发布后重算 |
| `GET /reports/{id}` / `trace` / `check` | 合计分列 / 逐项追溯 / 同币种同期来源核实 |

演示与测试（均使用独立临时数据库）：

```bash
cd backend
.venv/bin/python scripts/demo_premium_migration.py   # 全场景：旧金额+迟到更正+待核文字迁移、提交失败回滚、两期年报追溯
.venv/bin/python -m unittest discover tests -v       # 解析器与场景不变式
```
