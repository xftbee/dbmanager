# DBManager — 企业级数据库管理平台

> 类似阿里云 DMS，支持 MySQL · PostgreSQL · MongoDB · Redis，技术栈 Vue 3 + FastAPI。

![License](https://img.shields.io/badge/license-MIT-blue)
![Backend](https://img.shields.io/badge/backend-FastAPI%203.10-009688)
![Frontend](https://img.shields.io/badge/frontend-Vue%203%20%2B%20TypeScript-4FC08D)

---

## 功能特性

| 功能 | 说明 |
|---|---|
| 实例管理 | 支持 12 种数据库：MySQL/PostgreSQL/MongoDB/Redis/TiDB/OceanBase/ClickHouse/StarRocks/Doris/Greenplum/DM8 |
| SQL 查询编辑器 | Monaco Editor，语法高亮，多标签页，F5 执行 |
| 数据可视化浏览 | 树形展示 DB/表，数据/结构/索引三视图 |
| SQL 工单审批流 | 高危 SQL 自动识别，提交审批，状态跟踪 |
| 数据脱敏 | 手机/邮箱/身份证/银行卡/自定义正则，查询结果自动脱敏 |
| 监控大盘 | ECharts 实时 QPS/连接数/缓冲池/锁等待折线图 |
| 执行计划可视化 | EXPLAIN 树形节点 + 颜色标注全表扫描 |
| 表空间分析 | Top-N 大表/碎片率/优化建议 |
| 锁分析 | InnoDB 锁等待链/死锁/KILL 会话 |
| 任务调度 | APScheduler Cron 定时 SQL 任务 |
| AI SQL 助手 | 支持 Ollama 本地 / OpenAI 兼容 API 多轮对话 |
| SQL 优化器 | EXPLAIN + AI 自动分析，输出索引建议/SQL 改写 |
| 数据库知识库 | 14 种数据库类型 × 4 分类，共 66 篇内置文档 |
| 用户权限管理 | JWT 认证，管理员/普通用户/只读用户 |
| SQL 审计日志 | 统计卡片 + 分页，慢查询分析 |

---

## 快速启动

### 本地开发

**后端**
```bash
cd backend
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
uvicorn main:app --reload --host 0.0.0.0 --port 8000
```

**前端**
```bash
cd frontend
npm install
npm run dev -- --port 5173
```

### Docker 部署（生产）
```bash
cp backend/.env.example backend/.env
# 编辑 .env 中的 SECRET_KEY

docker-compose up -d --build
docker-compose logs -f
```

---

## 默认账户

| 账号 | 密码 | 角色 |
|---|---|---|
| `admin` | `Admin@123456` | 管理员 |

---

## 技术栈

**后端：** Python 3.10+ · FastAPI · SQLAlchemy 2.0 异步 ORM · MySQL/PostgreSQL/MongoDB/Redis · JWT

**前端：** Vue 3 · TypeScript · Vite 5 · Tailwind CSS · Monaco Editor · Pinia · ECharts

---

## License

MIT
