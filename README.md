# 天象厅边缘亮度标定

营盘科学馆天象厅光学组的纯后端工作流。换投影灯后沿穹顶偏角逐点测亮度，拼缝附近曲率变化较大。全局多项式会牵动其他角度，边缘外推不稳定，暗区与读数误差也容易混淆。向拼缝调参程序交付可复用样条系数、测点误差以及边缘复测位置。

## 目录结构

```text
├── backend/                   构建 FastAPI 服务和后台计算进程
│   ├── migrations/            PostgreSQL 建表脚本，定义用户、数据集、计算任务和审核记录
│   ├── scripts/               装载演示账号和样本数据
│   │   └── seed_demo.py       创建演示用户并导入本项目的样本批次
│   ├── src/                   API 和后台任务共用的 Python 源码
│   │   ├── app.py             FastAPI 应用入口，挂载路由和中间件
│   │   ├── worker.py          后台进程入口，领取并执行队列中的计算任务
│   │   ├── domain/            天象厅边缘亮度标定的输入约束、算法和样本生成逻辑
│   │   │   ├── contract.py    定义观测字段、取值范围和计算参数
│   │   │   ├── algorithm.py   实现三次 B 样条基展开
│   │   │   ├── retest.py      多结点留用、两次并发复测 minimax 选点与容差剔除
│   │   │   └── fixture.py     生成演示用的合成观测数据
│   │   ├── models/            读写 PostgreSQL 中的用户、数据集、任务和审计记录
│   │   ├── routes/            提供登录、数据集导入、任务查询和结果审核接口
│   │   ├── schemas/           校验数据集和计算任务的请求字段
│   │   └── services/          处理数据导入、执行计算，并导出审核通过的结果
│   ├── Dockerfile             构建 API 和后台进程共用的镜像
│   └── requirements.txt       后端 Python 依赖
├── gateway/                   Nginx 入口配置，将 HTTP 请求转发至后端 API
└── docker-compose.yml         配置网关、API、后台进程、PostgreSQL 和 Redis
```

## 本机启动

```bash
cp .env.example .env
docker compose up -d --build --wait
curl --fail http://127.0.0.1:18253/healthz
curl --fail http://127.0.0.1:18253/api/workflow
```

直接访问 API 使用端口 19253，通过网关使用 18253，PostgreSQL 映射至 17753。所有对外端口绑定到回环地址。`/openapi.json` 提供请求与响应结构。Redis、PostgreSQL、API、后台作业和 Nginx 网关各自带健康检查。

首次启动会按 `SEED_DEMO=true` 准备 `dome-ring-b-cal-08.csv` 的合成观测及三种角色。可在容器里执行 `docker compose exec -T backend python -m scripts.seed_demo` 重跑装载。密码 `Local-dome-2026!` 仅供本地演示。非演示部署应设置独立的 `JWT_SECRET` 和 `POSTGRES_PASSWORD`，禁用 `SEED_DEMO`，并按部署环境配置 TLS。手工清理使用 `docker compose down`。只有明确要清除本地数据时才加 `-v`。

| 用户 | 角色权限 |
|---|---|
| analyst | 导入观测、提交计算、浏览并下载已发布产物 |
| reviewer | 审核门槛、记录最终结论、读取审计、下载已发布产物 |
| reader | 查看观测、运行摘要和已发布产物 |

## 按班次交接

1. 分析员在 08:30 从 `POST /api/auth/login` 获得令牌。
2. 值班员通过 `GET /api/dome-luminance-reads` 定位 `dome-ring-b-cal-08.csv`。自有批次通过 `POST /api/dome-luminance-reads` 以名称和 JSON 行导入。CSV 文件通过 `POST /api/dome-luminance-reads/csv?name=<文件名>` 上传，请求类型为 `text/csv`。
3. 通过 `POST /api/runs` 提交 `dataset_id` 及可选 `parameters`。重复请求复用 `Idempotency-Key`。
4. 运行从 `queued` 进入 `running`，最终保存 `succeeded` 或 `failed`。使用 `GET /api/runs/{id}` 获取结果。通过 `GET /api/runs/{id}/triage` 分页取得待复核项。
5. 审核员检查 三次 B 样条基展开 指标 `holdout_mae_cd_m2`。门槛为 ≤ 4.5，低质量输出只能拒绝。
6. 审核员向 `PUT /api/runs/{id}/review` 写入 `approve` 或 `reject` 及说明。
7. 下游从 `GET /api/runs/{id}/release` 取带输入 SHA-256 的发布清单，并从同前缀的 `release.csv` 获取观测级或特征级交付。

登录请求样例

```bash
curl --fail http://127.0.0.1:18253/api/auth/login \
  -H 'Content-Type: application/json' \
  -d '{"username":"analyst","password":"Local-dome-2026!"}'
```

后续请求需提供 `Authorization: Bearer <access_token>`。读接口使用 `limit`、`offset` 分页。数据名称在同一工程内唯一，重复上传相同内容返回同一批次 ID。

## 下游接口

批准后可从 `GET /api/runs/{id}/release/feature-vector` 获取可选列特征投影。下游可按 `mode=all|routine|review` 筛选，并以 `limit` 和 `offset` 分页。每次分页都返回发布批次 SHA-256。

## 边缘复测规划

同批读数按 `knots=4..12` 全部拟合，保留留出 MAE ≤ 4.5 的样条（见 `src/domain/retest.py`）。收班前两次复测并发派出——等首个读数再选第二角会误班——选点最小化“两次测完后，存活样条对亮度是否低于 25 仍有分歧的角段总长”的最坏值。复测从批次已有角度（备测角）中选取，两个名额共享，已派角度不可更改，重试替换同角记录但不重复占名额。读数晚到照收；样条预测与读数差超过仪表容差（默认 5 cd/m²）即剔除，全部剔除则整批重标、全域 88° 计为未解。

1. 分析员 `POST /api/retest-plans`，提交 `dataset_id`、`shift` 与可选 `tolerance_cd_m2`，一次性取得两个并发复测角及最坏情况分歧长度。
2. `POST /api/retest-plans/{id}/readings` 回报复测读数（可迟到，可带 `retry=true` 修正）。
3. 审核员 `POST /api/retest-plans/{id}/close` 收尾；状态在全部样条被剔除时自动置为 `reflagged`。
4. `GET /api/retest-plans/{id}/readback?shift=<班次>` 按班次回读当前仍有分歧的角段、总长与重标标记。

规划的最坏情况在“某条存活样条为真、读数落在其容差带内”的假设上枚举：真样条不会被自身读数剔除；把所有样条都剔除的读数属于仪表故障，单独走重标分支，不参与选点优化。当样条在容差内不可辨识时（演示批次即如此），各角对最坏值相同，按角度确定性打平。

## 测试

```bash
cd backend && python -m pytest
```

领域逻辑（多结点留用、minimax 选点、容差剔除、重标与班次回读）为纯函数测试；服务层用内存 fake 数据层覆盖规划→读数→重标→重试→回读的完整编排，无需 PostgreSQL。

## 观测与算法

每行均需提供批次内唯一的 `id`。范围、参数默认值和错误由 `/api/workflow` 与 API 共同约束。

| 字段 | 输入范围 |
|---|---|
| `angle_deg` | 0–88 |
| `luminance_cd_m2` | 0–120 |
| `sector` | 0–3 |

调优字段为 `knots`。可查阅 `backend/src/domain/algorithm.py` 中的拟合、指标和导出字段。`fixture.py` 固定模拟数据随机种子，作业保存输入哈希及算法参数。演示数据用于验证代码和交接流程，门槛为该模拟团队的验收设置。

## 源码

- `backend/src/domain/` 定义观测、算法、复核门槛和样本。
- `backend/src/routes/`、`schemas/`、`services/`、`models/` 分别处理 HTTP、数据结构、业务和查询。
- `backend/src/worker.py` 执行后台任务。PostgreSQL 保存队列和领取租约，Redis 加速唤醒并执行请求配额。
- `backend/migrations/` 保存数据库约束。角色、作业状态及审核枚举同时见 `backend/src/enums.py`。

本地开发可在宿主机运行 Python 3.11。安装 `backend/requirements.txt` 并设置 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET` 后，在 `backend/` 执行 `uvicorn src.app:app` 及 `python -m src.worker`。也可以直接通过 Compose 验证完整工作流。

License: MIT
