#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DBManager 全面 API 测试报告
测试覆盖所有 21 个 API 模块
"""

import requests
import json
import time
from datetime import datetime
from html import escape

BASE_URL = "http://localhost:8000"

# 测试结果收集
results = []
module_results = {}

class TestResult:
    def __init__(self, module, name, method, url, status, expected, actual, detail=""):
        self.module = module
        self.name = name
        self.method = method
        self.url = url
        self.status = status  # PASS / FAIL / ERROR
        self.expected = expected
        self.actual = actual
        self.detail = detail
        self.duration = 0

def record(result: TestResult):
    results.append(result)
    if result.module not in module_results:
        module_results[result.module] = {"pass": 0, "fail": 0, "error": 0, "total": 0}
    module_results[result.module]["total"] += 1
    if result.status == "PASS":
        module_results[result.module]["pass"] += 1
    elif result.status == "FAIL":
        module_results[result.module]["fail"] += 1
    else:
        module_results[result.module]["error"] += 1

def api_call(method, url, data=None, headers=None, expected_status=200, module="Unknown", name=""):
    start = time.time()
    try:
        if method == "GET":
            r = requests.get(f"{BASE_URL}{url}", headers=headers, timeout=10)
        elif method == "POST":
            r = requests.post(f"{BASE_URL}{url}", json=data, headers=headers, timeout=10)
        elif method == "PUT":
            r = requests.put(f"{BASE_URL}{url}", json=data, headers=headers, timeout=10)
        elif method == "DELETE":
            r = requests.delete(f"{BASE_URL}{url}", headers=headers, timeout=10)
        else:
            r = requests.get(f"{BASE_URL}{url}", headers=headers, timeout=10)

        duration = time.time() - start
        actual_status = r.status_code
        ok = actual_status == expected_status
        status = "PASS" if ok else "FAIL"

        detail = ""
        if ok:
            try:
                body = r.json()
                if isinstance(body, dict):
                    detail = json.dumps(body, ensure_ascii=False)[:200]
            except:
                detail = r.text[:200]
        else:
            try:
                detail = r.json() if r.headers.get("content-type","").startswith("application/json") else r.text[:300]
                detail = json.dumps(detail, ensure_ascii=False) if isinstance(detail, dict) else str(detail)
            except:
                detail = r.text[:300]

        tr = TestResult(module, name, method, url, status, expected_status, actual_status, detail)
        tr.duration = duration
        record(tr)
        return r
    except Exception as e:
        duration = time.time() - start
        tr = TestResult(module, name, method, url, "ERROR", expected_status, str(e)[:100], str(e))
        tr.duration = duration
        record(tr)
        return None

# ============================================================
# 1. 健康检查
# ============================================================
def test_health():
    r = api_call("GET", "/api/health", module="健康检查", name="健康检查接口", expected_status=200)

# ============================================================
# 2. 认证模块
# ============================================================
TOKEN = None
USER_ID = None

def test_auth():
    global TOKEN, USER_ID
    # 登录
    r = api_call("POST", "/api/v1/auth/login",
                 data={"username": "admin", "password": "Admin@123456"},
                 module="认证", name="管理员登录", expected_status=200)
    if r and r.status_code == 200:
        data = r.json()
        TOKEN = data.get("access_token") or data.get("token")
        if TOKEN:
            USER_ID = 1  # admin
            print(f"  [登录成功] token: {TOKEN[:30]}...")

    # 错误密码登录
    api_call("POST", "/api/v1/auth/login",
             data={"username": "admin", "password": "wrong"},
             module="认证", name="错误密码登录", expected_status=401)

    # 获取当前用户信息
    if TOKEN:
        api_call("GET", "/api/v1/users/me",
                 headers={"Authorization": f"Bearer {TOKEN}"},
                 module="认证", name="获取当前用户信息", expected_status=200)

    # 修改密码
    if TOKEN:
        api_call("PUT", "/api/v1/users/change-password",
                 data={"old_password": "Admin@123456", "new_password": "Admin@123456"},
                 headers={"Authorization": f"Bearer {TOKEN}"},
                 module="认证", name="修改密码（原密码相同）", expected_status=200)

# ============================================================
# 3. 用户管理
# ============================================================
def test_users():
    if not TOKEN:
        return
    # 用户列表
    api_call("GET", "/api/v1/users/",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="用户管理", name="用户列表", expected_status=200)

    # 创建测试用户
    r = api_call("POST", "/api/v1/users/",
                 data={"username": f"test_user_{int(time.time())}", "password": "Test@123456", "role": "user", "email": "test@test.com"},
                 headers={"Authorization": f"Bearer {TOKEN}"},
                 module="用户管理", name="创建用户", expected_status=200)

# ============================================================
# 4. 实例管理
# ============================================================
def test_instances():
    if not TOKEN:
        return
    # 实例列表
    api_call("GET", "/api/v1/instances/",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="实例管理", name="实例列表", expected_status=200)

    # 数据库类型列表
    api_call("GET", "/api/v1/instances/db-types",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="实例管理", name="数据库类型列表", expected_status=200)

    # 创建测试实例
    r = api_call("POST", "/api/v1/instances/",
                 data={
                     "name": f"test_instance_{int(time.time())}",
                     "db_type": "MySQL",
                     "host": "127.0.0.1",
                     "port": 3306,
                     "username": "root",
                     "password": "",
                     "description": "测试实例"
                 },
                 headers={"Authorization": f"Bearer {TOKEN}"},
                 module="实例管理", name="创建实例", expected_status=200)

    # 测试连接
    api_call("POST", "/api/v1/instances/test-connection",
             data={"host": "127.0.0.1", "port": 3306, "username": "root", "password": "", "db_type": "MySQL"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="实例管理", name="测试连接", expected_status=200)

# ============================================================
# 5. 连接管理（旧版兼容）
# ============================================================
def test_connections():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/connections/",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="连接管理", name="连接列表", expected_status=200)

# ============================================================
# 6. SQL 查询
# ============================================================
def test_query():
    if not TOKEN:
        return
    # 执行简单查询
    api_call("POST", "/api/v1/query/execute",
             data={"sql": "SELECT 1 AS test", "instance_id": 1, "database": "mysql"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL查询", name="执行 SELECT 查询", expected_status=200)

    # SQL 收藏列表
    api_call("GET", "/api/v1/query/favorites",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL查询", name="SQL收藏列表", expected_status=200)

# ============================================================
# 7. SQL 审计
# ============================================================
def test_audit():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/audit/logs",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL审计", name="审计日志列表", expected_status=200)

    api_call("GET", "/api/v1/audit/stats",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL审计", name="审计统计", expected_status=200)

# ============================================================
# 8. 权限管理
# ============================================================
def test_permissions():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/permissions/",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="权限管理", name="权限申请列表", expected_status=200)

    # 申请权限
    api_call("POST", "/api/v1/permissions/apply",
             data={"instance_id": 1, "databases": ["mysql"], "reason": "API自动测试申请"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="权限管理", name="申请权限", expected_status=200)

    # 我的有效权限
    api_call("GET", "/api/v1/permissions/my-access",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="权限管理", name="我的有效权限", expected_status=200)

# ============================================================
# 9. 知识库
# ============================================================
def test_knowledge():
    if not TOKEN:
        return
    # 分类列表
    api_call("GET", "/api/v1/knowledge/categories",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="知识库", name="知识库分类列表", expected_status=200)

    # 章节列表
    api_call("GET", "/api/v1/knowledge/sections",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="知识库", name="知识库章节列表", expected_status=200)

    # 搜索
    api_call("GET", "/api/v1/knowledge/search?keyword=MySQL",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="知识库", name="搜索MySQL相关文章", expected_status=200)

    # 文章列表（分类ID=1, MySQL）
    api_call("GET", "/api/v1/knowledge/categories/1/articles",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="知识库", name="MySQL分类文章列表", expected_status=200)

    # 章节文章（section_id=110, PostgreSQL）
    api_call("GET", "/api/v1/knowledge/sections/110/articles",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="知识库", name="PostgreSQL章节文章列表", expected_status=200)

# ============================================================
# 10. 监控模块
# ============================================================
def test_monitor():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/monitor/metrics",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="监控", name="监控指标", expected_status=200)

    api_call("GET", "/api/v1/monitor/metrics?instance_id=1",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="监控", name="实例监控指标", expected_status=200)

# ============================================================
# 11. 运维管理
# ============================================================
def test_ops():
    if not TOKEN:
        return
    # DDL 查看
    api_call("GET", "/api/v1/ops/ddl?instance_id=1&database=mysql",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="运维管理", name="DDL查看", expected_status=200)

    # Binlog 查看
    api_call("GET", "/api/v1/ops/binlog?instance_id=1",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="运维管理", name="Binlog查看", expected_status=200)

    # 主从复制状态
    api_call("GET", "/api/v1/ops/replication?instance_id=1",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="运维管理", name="主从复制状态", expected_status=200)

# ============================================================
# 12. SQL 工单审批
# ============================================================
def test_workflow():
    if not TOKEN:
        return
    # 工单列表
    api_call("GET", "/api/v1/workflow/orders",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL工单", name="工单列表", expected_status=200)

    # 创建工单
    api_call("POST", "/api/v1/workflow/orders",
             data={"sql": "SELECT 1", "database": "mysql", "instance_id": 1, "reason": "API测试工单"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="SQL工单", name="创建工单", expected_status=200)

# ============================================================
# 13. 数据脱敏
# ============================================================
def test_masking():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/masking/rules",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="数据脱敏", name="脱敏规则列表", expected_status=200)

    # 创建脱敏规则
    api_call("POST", "/api/v1/masking/rules",
             data={"rule_name": "test_phone", "pattern": "phone", "mask_type": "partial"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="数据脱敏", name="创建脱敏规则", expected_status=200)

# ============================================================
# 14. 监控大盘
# ============================================================
def test_dashboard():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/dashboard/stats",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="监控大盘", name="仪表盘统计", expected_status=200)

# ============================================================
# 15. 表空间分析
# ============================================================
def test_tablespace():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/tablespace/analyze?instance_id=1",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="表空间", name="表空间分析", expected_status=200)

# ============================================================
# 16. 锁分析
# ============================================================
def test_lock():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/lock/analyze?instance_id=1",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="锁分析", name="锁分析", expected_status=200)

# ============================================================
# 17. 定时任务
# ============================================================
def test_scheduler():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/scheduler/tasks",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="定时任务", name="任务列表", expected_status=200)

    # 创建测试任务
    api_call("POST", "/api/v1/scheduler/tasks",
             data={
                 "name": f"test_task_{int(time.time())}",
                 "sql_content": "SELECT 1",
                 "instance_id": 1,
                 "database_name": "mysql",
                 "cron_expression": "0 0 * * *",
                 "description": "API测试任务"
             },
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="定时任务", name="创建任务", expected_status=200)

# ============================================================
# 18. AI SQL 助手
# ============================================================
def test_ai():
    if not TOKEN:
        return
    api_call("POST", "/api/v1/ai/test-connection",
             data={"provider": "ollama", "base_url": "http://localhost:11434"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="AI助手", name="测试AI连接", expected_status=200)

    # 聊天（即使没连上 AI 服务，接口应能正常返回）
    api_call("POST", "/api/v1/ai/chat",
             data={"message": "查询所有用户", "history": [], "config": {"provider": "ollama"}},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="AI助手", name="AI聊天", expected_status=500)  # 没有Ollama时预期500

# ============================================================
# 19. 敏感数据发现
# ============================================================
def test_sensitive_data():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/sensitive-data/scan?instance_id=1&database=mysql",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="敏感数据", name="敏感数据扫描", expected_status=200)

# ============================================================
# 20. 备份恢复
# ============================================================
def test_backup():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/backup/list",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="备份恢复", name="备份列表", expected_status=200)

    api_call("POST", "/api/v1/backup/create",
             data={"instance_id": 1, "database": "mysql", "backup_type": "full"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="备份恢复", name="创建备份", expected_status=200)

# ============================================================
# 21. 告警管理
# ============================================================
def test_alert():
    if not TOKEN:
        return
    api_call("GET", "/api/v1/alert/rules",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="告警管理", name="告警规则列表", expected_status=200)

    api_call("GET", "/api/v1/alert/alerts",
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="告警管理", name="告警列表", expected_status=200)

# ============================================================
# 22. OpenAPI 文档
# ============================================================
def test_docs():
    api_call("GET", "/api/docs", module="API文档", name="Swagger文档", expected_status=200)
    api_call("GET", "/openapi.json", module="API文档", name="OpenAPI Schema", expected_status=200)

# ============================================================
# 23. 数据导入导出
# ============================================================
def test_import_export():
    if not TOKEN:
        return
    api_call("POST", "/api/v1/query/export",
             data={"sql": "SELECT 1 AS col1", "format": "csv", "instance_id": 1, "database": "mysql"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="数据导入导出", name="CSV导出", expected_status=200)

    api_call("POST", "/api/v1/query/export",
             data={"sql": "SELECT 1 AS col1", "format": "json", "instance_id": 1, "database": "mysql"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="数据导入导出", name="JSON导出", expected_status=200)

# ============================================================
# 24. 执行计划分析
# ============================================================
def test_explain():
    if not TOKEN:
        return
    api_call("POST", "/api/v1/query/explain",
             data={"sql": "SELECT * FROM user LIMIT 1", "instance_id": 1, "database": "dbmanager"},
             headers={"Authorization": f"Bearer {TOKEN}"},
             module="执行计划", name="EXPLAIN分析", expected_status=200)


# ============================================================
# 生成 HTML 报告
# ============================================================
def generate_report():
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    total = len(results)
    passed = sum(1 for r in results if r.status == "PASS")
    failed = sum(1 for r in results if r.status == "FAIL")
    errors = sum(1 for r in results if r.status == "ERROR")
    pass_rate = (passed / total * 100) if total > 0 else 0
    total_duration = sum(r.duration for r in results)

    # 模块汇总表
    module_rows = ""
    for mod, stats in module_results.items():
        color = "#22c55e" if stats["fail"] == 0 and stats["error"] == 0 else "#ef4444"
        module_rows += f"""
        <tr>
            <td class="font-medium">{escape(mod)}</td>
            <td>{stats['total']}</td>
            <td class="text-green-600 font-medium">{stats['pass']}</td>
            <td class="text-red-600">{stats['fail']}</td>
            <td class="text-orange-600">{stats['error']}</td>
            <td>
                <div class="w-full bg-gray-200 rounded-full h-2">
                    <div class="h-2 rounded-full" style="width:{stats['pass']/max(stats['total'],1)*100}%;background:{color}"></div>
                </div>
            </td>
        </tr>"""

    # 详细结果表
    detail_rows = ""
    for i, r in enumerate(results, 1):
        status_badge = {
            "PASS": '<span class="px-2 py-1 rounded text-xs font-medium bg-green-100 text-green-800">PASS</span>',
            "FAIL": '<span class="px-2 py-1 rounded text-xs font-medium bg-red-100 text-red-800">FAIL</span>',
            "ERROR": '<span class="px-2 py-1 rounded text-xs font-medium bg-orange-100 text-orange-800">ERROR</span>',
        }.get(r.status, r.status)

        detail_rows += f"""
        <tr class="{'bg-red-50' if r.status != 'PASS' else ''}">
            <td class="text-center">{i}</td>
            <td>{escape(r.module)}</td>
            <td class="font-medium">{escape(r.name)}</td>
            <td><span class="text-xs font-mono px-1 py-0.5 rounded bg-gray-100">{r.method}</span></td>
            <td class="text-xs font-mono text-gray-500">{escape(r.url[:60])}</td>
            <td>{status_badge}</td>
            <td class="text-center">{r.expected}</td>
            <td class="text-center">{r.actual}</td>
            <td class="text-right">{r.duration:.3f}s</td>
            <td class="text-xs text-gray-500 max-w-xs truncate" title="{escape(r.detail)}">{escape(r.detail[:80])}</td>
        </tr>"""

    # 失败用例汇总
    failed_cases = [r for r in results if r.status != "PASS"]
    fail_detail = ""
    for r in failed_cases:
        fail_detail += f"""
        <div class="border border-red-200 rounded-lg p-4 bg-red-50">
            <div class="flex items-center gap-2 mb-2">
                <span class="px-2 py-1 rounded text-xs font-bold bg-red-500 text-white">{r.status}</span>
                <span class="font-medium">{escape(r.module)} - {escape(r.name)}</span>
            </div>
            <p class="text-sm text-gray-600"><b>请求:</b> {r.method} {escape(r.url)}</p>
            <p class="text-sm text-gray-600"><b>期望状态码:</b> {r.expected} | <b>实际状态码:</b> {r.actual}</p>
            <p class="text-sm text-gray-600"><b>详情:</b> {escape(r.detail[:300])}</p>
        </div>"""

    html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>DBManager API 测试报告</title>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f8fafc; color: #1e293b; padding: 24px; }}
        .container {{ max-width: 1400px; margin: 0 auto; }}
        h1 {{ font-size: 28px; font-weight: 800; margin-bottom: 8px; }}
        h2 {{ font-size: 20px; font-weight: 700; margin: 24px 0 12px; color: #334155; }}
        .meta {{ color: #64748b; font-size: 14px; margin-bottom: 24px; }}
        .cards {{ display: grid; grid-template-columns: repeat(5, 1fr); gap: 16px; margin-bottom: 32px; }}
        .card {{ background: white; border-radius: 12px; padding: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); text-align: center; }}
        .card .num {{ font-size: 36px; font-weight: 800; }}
        .card .label {{ font-size: 13px; color: #64748b; margin-top: 4px; }}
        .card.blue .num {{ color: #3b82f6; }}
        .card.green .num {{ color: #22c55e; }}
        .card.red .num {{ color: #ef4444; }}
        .card.orange .num {{ color: #f97316; }}
        .card.purple .num {{ color: #8b5cf6; }}
        table {{ width: 100%; border-collapse: collapse; background: white; border-radius: 12px; overflow: hidden; box-shadow: 0 1px 3px rgba(0,0,0,0.08); margin-bottom: 24px; }}
        th {{ background: #f1f5f9; padding: 12px 16px; text-align: left; font-size: 13px; font-weight: 600; color: #475569; border-bottom: 1px solid #e2e8f0; }}
        td {{ padding: 10px 16px; border-bottom: 1px solid #f1f5f9; font-size: 13px; }}
        tr:hover {{ background: #f8fafc; }}
        .badge {{ display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: 600; }}
        .badge-pass {{ background: #dcfce7; color: #166534; }}
        .badge-fail {{ background: #fef2f2; color: #991b1b; }}
        .badge-error {{ background: #fff7ed; color: #9a3412; }}
        .progress-bar {{ width: 100%; height: 8px; background: #e2e8f0; border-radius: 4px; overflow: hidden; }}
        .progress-fill {{ height: 100%; border-radius: 4px; transition: width 0.3s; }}
        .section {{ background: white; border-radius: 12px; padding: 20px; box-shadow: 0 1px 3px rgba(0,0,0,0.08); margin-bottom: 24px; }}
        .fail-card {{ border: 1px solid #fecaca; border-radius: 8px; padding: 16px; margin-bottom: 12px; background: #fff5f5; }}
        .fail-card .title {{ font-weight: 600; color: #dc2626; margin-bottom: 8px; }}
        .fail-card p {{ font-size: 13px; color: #64748b; margin: 4px 0; }}
        .overall-bar {{ width: 100%; height: 24px; background: #fee2e2; border-radius: 12px; overflow: hidden; margin: 16px 0; }}
        .overall-fill {{ height: 100%; background: linear-gradient(90deg, #22c55e, #4ade80); border-radius: 12px; display: flex; align-items: center; justify-content: center; color: white; font-size: 12px; font-weight: 700; }}
    </style>
</head>
<body>
<div class="container">
    <h1>DBManager API 全面测试报告</h1>
    <p class="meta">生成时间: {now} | 基地址: {BASE_URL} | 测试用例: {total} | 耗时: {total_duration:.2f}s</p>

    <div class="cards">
        <div class="card blue"><div class="num">{total}</div><div class="label">总用例数</div></div>
        <div class="card green"><div class="num">{passed}</div><div class="label">通过</div></div>
        <div class="card red"><div class="num">{failed}</div><div class="label">失败</div></div>
        <div class="card orange"><div class="num">{errors}</div><div class="label">异常</div></div>
        <div class="card purple"><div class="num">{pass_rate:.1f}%</div><div class="label">通过率</div></div>
    </div>

    <div class="overall-bar">
        <div class="overall-fill" style="width: {pass_rate}%">{pass_rate:.1f}%</div>
    </div>

    <h2>模块测试汇总</h2>
    <table>
        <thead>
            <tr><th>模块</th><th>用例数</th><th>通过</th><th>失败</th><th>异常</th><th>通过率</th></tr>
        </thead>
        <tbody>{module_rows}</tbody>
    </table>

    <h2>失败用例详情 ({len(failed_cases)})</h2>
    <div class="section">
        {'<p style="color:#22c55e;font-weight:600;">所有用例均通过，无失败记录。</p>' if not failed_cases else fail_detail}
    </div>

    <h2>详细测试结果</h2>
    <table>
        <thead>
            <tr>
                <th style="width:40px">#</th>
                <th>模块</th>
                <th>用例名称</th>
                <th>方法</th>
                <th>URL</th>
                <th>状态</th>
                <th>期望</th>
                <th>实际</th>
                <th>耗时</th>
                <th>详情</th>
            </tr>
        </thead>
        <tbody>{detail_rows}</tbody>
    </table>

    <p class="meta" style="text-align:center;margin-top:32px;">DBManager API 测试报告 | 由自动化测试脚本生成</p>
</div>
</body>
</html>"""

    report_path = "/Users/xufengtao/WorkBuddy/20260323233130/dbmanager/backend/test_report.html"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"\n{'='*60}")
    print(f"测试完成！报告已生成: {report_path}")
    print(f"总计: {total} | 通过: {passed} | 失败: {failed} | 异常: {errors} | 通过率: {pass_rate:.1f}%")
    print(f"{'='*60}")
    return report_path

# ============================================================
# 主流程
# ============================================================
if __name__ == "__main__":
    print("=" * 60)
    print("DBManager API 全面测试")
    print(f"目标: {BASE_URL}")
    print(f"时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    tests = [
        ("健康检查", test_health),
        ("认证", test_auth),
        ("用户管理", test_users),
        ("实例管理", test_instances),
        ("连接管理", test_connections),
        ("SQL查询", test_query),
        ("SQL审计", test_audit),
        ("权限管理", test_permissions),
        ("知识库", test_knowledge),
        ("监控", test_monitor),
        ("运维管理", test_ops),
        ("SQL工单", test_workflow),
        ("数据脱敏", test_masking),
        ("监控大盘", test_dashboard),
        ("表空间", test_tablespace),
        ("锁分析", test_lock),
        ("定时任务", test_scheduler),
        ("AI助手", test_ai),
        ("敏感数据", test_sensitive_data),
        ("备份恢复", test_backup),
        ("告警管理", test_alert),
        ("API文档", test_docs),
        ("数据导入导出", test_import_export),
        ("执行计划", test_explain),
    ]

    for name, fn in tests:
        print(f"\n--- 测试: {name} ---")
        try:
            fn()
        except Exception as e:
            print(f"  [模块异常] {e}")

    report_path = generate_report()
    print(f"\n报告路径: {report_path}")
