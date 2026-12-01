# 水域生态巡护记录

巡护员、监测员和河长在移动端中记录水域生态巡护路线、水质采样与岸线变化，支持离线工作、断网回传和现场照片归档。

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
│   ├── app/services/<key>.py    每个模块独立领域逻辑
│   ├── app/services/base.py     共享服务骨架
│   └── app/store.py          内存数据仓库与示例数据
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
| 巡护路线 | `patrol_route` | 路线 | 路线名称、起止点位、巡护频次 |
| 水质采样 | `water_sample` | 采样记录 | 采样点、pH值、溶解氧 |
| 岸线变化 | `bankline` | 岸线记录 | 观测点位、变化类型、变化幅度 |
| 物种观察 | `species` | 物种记录 | 物种名称、个体数量、观察生境 |
| 气象观测 | `weather` | 气象记录 | 观测时间、气温、风速 |
| 现场影像 | `photo` | 影像记录 | 拍摄位置、拍摄时间、图片描述 |
| 污染事件 | `pollution` | 事件记录 | 事件描述、发现位置、污染类型 |
| 监测设备 | `device` | 设备 | 设备编号、设备类型、安装位置 |
| 离线同步 | `offline_sync` | 同步队列 | 同步类型、数据条数、创建时间 |
| 任务派发 | `dispatch` | 任务单 | 任务内容、指派人员、执行时段、滩口、值守班次 |
| 月度简报 | `report` | 简报 | 简报周期、覆盖河段、异常项数 |
| 整改督办 | `rectify` | 整改单 | 整改事项、责任单位、整改期限 |
| 季度评估 | `season_report` | 评估报告 | 评估指标、数据来源、评分结果 |
| 本底调查 | `baseline` | 调查记录 | 调查区域、调查方法、调查人员 |
| 预警阈值 | `warning` | 阈值配置 | 监测指标、预警上限、预警下限 |
| 巡护船艇 | `vehicle` | 船艇记录 | 船艇编号、船艇类型、巡航里程 |
| 协调会议 | `meeting` | 会议记录 | 会议主题、参会单位、决议事项 |
| 界桩标识 | `marker` | 界桩 | 界桩编号、经纬度、设置日期 |

## 船艇缺口回执

无船巡护不再按空位直接派人派船，而是先留一张**船艇缺口回执**，由巡护船艇侧继续办理分配。

- 等待状态分开说明：`暂时没有结果`（尚未核对或时段无法解析）、`读取失败`（船艇/承诺数据源异常）、
  `无可用船`（读取成功且逐艘核对后确实没有船）、`船号冲突`（想要的船已被别的任务正式承诺）。
  读取失败绝不当作该时段无船。
- 船号只按船艇 `id` 正式承诺；同一船艇编号重复时不猜位置，要求值守员确认唯一船号。
- 同一船在重叠时段只能承诺给一个任务；分配在一笔写事务内完成，两个重叠请求同时提交时只有一个能取得船号。
- 承诺带着提交时的时段快照；任务改班只更新任务自身的执行时段，旧回执与已承诺船号仍可回查。
- 迟到回航先在巡护船艇同步（`同步回航`，按实际到港时间记录，可把实际回航时间填在“回航时间”里），
  再到任务派发查看原缺口是否还归当班。迟到回航只挡住它赶不上的那个时段；之后改到更晚时段的任务仍可正常配船。
- 新值守员回到手机，用 `GET /api/vessel-gap/queue?shift=晚班` 看哪些任务仍等船。

主要接口：

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/api/vessel-gap/queue` | 仍等船的回执，可按班次/滩口筛选 |
| GET | `/api/dispatch/{id}/vessel-gap` | 任务侧回查此前申请、改班对比与已承诺船号 |
| GET | `/api/dispatch/{id}/vessel-availability` | 按时段核对船艇，区分读取失败与确实无船 |
| POST | `/api/dispatch/{id}/vessel-gap` | 生成船艇缺口回执（派发任务时也会自动生成） |
| POST | `/api/vessel-gap/{id}/check` | 重新核对回执 |
| POST | `/api/vessel-gap/{id}/assign` | 正式承诺船号，需 `vessel_id` 或唯一 `vessel_no` |
| GET | `/api/vehicle/{id}/vessel-gap-queue` | 巡护船艇侧按回执继续办理分配 |

## 约定

- 全部模块共享`frontend/src/views/WorkbenchView.vue|tsx`和一套资源路由。
- 各模块的校验和状态流转位于对应的服务文件中。
- 列表接口统一返回 `{ items, total, page, size }`，动作接口统一返回 `{ ok, message }`。
- 状态流转只允许在 `app/services` 里改，路由层不做业务判断。
