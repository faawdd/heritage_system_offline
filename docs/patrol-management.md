# 文物巡查管理

## 功能

- **批量分配**：在线系统「文物管理 → 巡查管理」（`/static/frontend/heritage/inspections/management`）中，可为多名“文物看护员”用户组成员同时分配乡镇（展开为该乡镇全部文物点）和/或指定文物点；支持“追加”或“替换所选人员全部分配”。
- **点位选择**：按文物名称/四普编号搜索，并组合乡镇、类别筛选；分页勾选跨页保留，支持选择本页、选择当前筛选全部、取消当前筛选选择或清空手动选择。单点周期规则使用虚拟列表搜索，避免一次渲染全部文物点。
- **坎儿井参与计划**：每次分配可切换“包含坎儿井”，默认包含以兼容原有行为。按类别为坎儿井或名称含“坎儿井”识别；开关同时约束整乡镇展开与手动选点。关闭后已选坎儿井暂不参与本次计划，打开后可重新纳入。追加不会取消已有任务；替换会移除不在新计划内的已有分配。排除后没有可分配点位时拒绝操作，不清空已有任务。
- **分配预览与管理**：分配前显示所选看护员数及每人去重后的目标点数。“乡镇区域”是整乡镇分配，点位列表的筛选不缩小该范围。已有分配支持看护员、乡镇、类别、关键字和逾期筛选、分页及跨页取消选择。
- **巡查期限**：按文物等级或单个文物点设置巡查周期（天），单点规则优先。到期时间 = 该巡查员对该点最近一次巡查时间（未巡查则为分配时间）+ 周期；无规则则不设期限。
- **多照片**：每条巡查记录最多 20 张照片，单张不超过 10MB。首张照片仍保存在 `InspectionRecord.photo` 以兼容旧接口，其余保存在 `InspectionPhoto`。
- **App 离线巡查**：看护员只能巡查已分配的文物点。App 首次登录须联网并缓存任务；之后可离线提交，照片存于本机，联网后自动补传。补传时使用 `client_id` 做幂等，并保留现场的 `inspect_time`。
- **巡查距离**：App 以首次添加照片时采用的定位坐标与任务清单中的文物点坐标计算球面直线距离，随记录以米保存；定位或点位坐标不可用时为空，旧记录不推算。结果受定位和任务数据误差影响，不是道路距离。
- **看护员绩效管理**：在线系统「文物管理 → 看护员绩效管理」按月联动巡查记录、任务分配和周期规则，自动给出“巡查履职、信息上报”建议分；由管理员复核应急处置、学习培训、装备车辆、宣传纪律，登记奖励/处分事件并定稿。考核口径为制度附件六类指标，共 100 分，加分合计最多计 10 分，90 分及以上为优秀、70—89 分为合格、70 分以下为不合格；一票否决事项直接评为不合格。`offline2` 无任务分配表时自动降级为巡查记录、现场证据统计加人工频次核定。

乡镇优先取关联登记档案的 `township`；若未关联，则按首页统计的规则从文物点地址中解析乡镇。

## 权限

| 角色 | 巡查管理页面 | 修改分配/期限 | App 巡查范围 |
| --- | --- | --- | --- |
| 超级管理员 / 管理员 | 可见 | 可修改 | 全部文物点 |
| 管理员用户组 | 可见 | 只读 | 不可上报 |
| 文物看护员 | 不可见 | — | 仅已分配文物点 |

## 接口

- `GET/POST /api/v1/inspections/management/`（Django）：读取数据，以及执行 `assign` / `unassign` / `rule` 操作。
  - `GET` 的点位提供 `category`、`category_label`、`is_kanerjing`，分配记录提供四普编号及类别，`categories` 提供筛选选项。
  - `assign` 可传 `include_kanerjing`（JSON 布尔值），省略时为 `true`；`false` 时服务端排除所选范围内的坎儿井，非布尔值返回 400。
- `GET /app-api/api/inspections/tasks`（FastAPI）：返回当前巡查员的任务及到期时间。
- `GET /app-api/api/inspections/records`：按当前权限分页查看巡查记录（`page`、`page_size`、`status=all|ok|bad`）。看护员仅看本人记录；管理员看本人及当前有任意任务分配的看护员的全部记录；超级管理员可查看所有记录。任务取消或角色调整后，联网查询立即按当前权限收窄；App 离线缓存仅为上次查询的快照。
- `GET /app-api/api/inspections/mine` 保持只返回本人最近 100 条，用于首页个人统计。
- `GET /app-api/api/inspections/capabilities`：返回 `distance_meters` 能力，供 App 在补传前确认服务器支持。
- `POST /app-api/api/inspections/upload`：可重复提交 `photos` 字段（兼容旧的 `photo` 字段），可选 `client_id`（UUID）、`inspect_time`（ISO 时间，最多允许比服务器时间超前 10 分钟）及 `distance_meters`（非负的球面直线距离，单位米）。
- `GET /app-api/api/admin/inspection-management-entry`：App 管理员工具跳转到网页版巡查管理。
- `GET /api/v1/inspections/performance/?period=YYYY-MM`：读取当月考核汇总、巡查联动统计、六类评分、奖惩事件及 12 条制度映射。
- `POST /api/v1/inspections/performance/`：执行 `save_assessment`、`reopen`、`add_event`、`delete_event` 操作；仅具备核心数据修改权限的管理员可写。

## 部署

本功能包含数据库迁移 `core/migrations/0040_inspection_management.py`、`core/migrations/0041_inspectionrecord_distance_meters.py` 和 `core/migrations/0043_caretaker_performance.py`。部署时需要先更新服务端再更新 App：

```bash
cp db.sqlite3 db.sqlite3.bak.$(date +%Y%m%d%H%M)   # 先备份
.venv/bin/python manage.py migrate
cd frontend && npm run build                      # 如静态资源未随代码提交
# 重启 Django（Gunicorn/uWSGI）与 FastAPI（uvicorn）服务
```

未执行迁移或未重启服务时，巡查管理页面会报 404 或数据表不存在，且页面会退回“仅可查看”状态。
