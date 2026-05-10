#!/usr/bin/env python3
"""系统完整API测试脚本"""
import requests
import json

BASE = "http://127.0.0.1:8000"
TOKEN = "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9.eyJzdWIiOiIxIiwiZXhwIjoxNzc3OTkxMTk1LCJ0eXBlIjoiYWNjZXNzIn0.giRDsLucfFwuZX9fdreXCHWdHDcxJ6t9GfW2BN-4Y6Q"
headers = {"Authorization": f"Bearer {TOKEN}"}

def test(name, method, path, **kwargs):
    url = f"{BASE}{path}"
    try:
        r = requests.request(method, url, headers=headers, **kwargs)
        status = r.status_code
        if status == 200:
            data = r.json()
            if isinstance(data, list):
                print(f"✅ {name}: {status} - 返回 {len(data)} 条记录")
            elif isinstance(data, dict):
                if "total" in data:
                    print(f"✅ {name}: {status} - total={data['total']}")
                else:
                    print(f"✅ {name}: {status} - {list(data.keys())[:5]}")
            else:
                print(f"✅ {name}: {status}")
        else:
            print(f"❌ {name}: {status} - {r.text[:100]}")
    except Exception as e:
        print(f"💥 {name}: 异常 - {e}")

print("=" * 50)
print("DBManager 系统完整测试")
print("=" * 50)

# 1. 认证
print("\n【认证模块】")
test("登录", "POST", "/api/v1/auth/login", 
     json={"username": "admin", "password": "Admin@123456"},
     headers={"Content-Type": "application/json"})
test("获取当前用户(/users/me)", "GET", "/api/v1/users/me")
test("登出", "POST", "/api/v1/auth/logout")

# 2. 用户管理
print("\n【用户管理】")
test("用户列表", "GET", "/api/v1/users")

# 3. 实例管理
print("\n【实例管理】")
test("实例列表", "GET", "/api/v1/instances")

# 4. 连接管理(兼容)
print("\n【连接管理】")
test("连接列表", "GET", "/api/v1/connections")

# 5. 权限管理
print("\n【权限管理】")
test("权限申请列表", "GET", "/api/v1/permissions")

# 6. 审计日志
print("\n【审计日志】")
test("审计日志列表", "GET", "/api/v1/audit/logs?page=1&page_size=3")
test("慢查询列表", "GET", "/api/v1/audit/slow-queries")
test("审计统计", "GET", "/api/v1/audit/stats")

# 7. 知识库
print("\n【知识库】")
test("分类列表", "GET", "/api/v1/knowledge/categories")
test("知识库统计", "GET", "/api/v1/knowledge/stats")

# 8. 工单审批
print("\n【SQL工单审批】")
test("工单列表", "GET", "/api/v1/workflow")

# 9. 数据脱敏
print("\n【数据脱敏】")
test("脱敏规则列表", "GET", "/api/v1/masking/rules")

# 10. 监控
print("\n【监控大盘】")
test("监控大盘数据", "GET", "/api/v1/monitor/dashboard?connection_id=1")

# 11. 表空间
print("\n【表空间分析】")
test("表空间概览", "GET", "/api/v1/tablespace/overview?connection_id=1")

# 12. 锁分析
print("\n【锁分析】")
test("锁等待列表", "GET", "/api/v1/lock/wait-chains?connection_id=1")

# 13. 定时任务
print("\n【任务调度】")
test("定时任务列表", "GET", "/api/v1/scheduler/jobs")

# 14. AI SQL助手
print("\n【AI SQL助手】")
test("AI会话列表", "GET", "/api/v1/ai/conversations")

# 15. SQL优化器
print("\n【SQL优化器】")
# 这个通常是POST，先测试GET（可能不存在）

print("\n" + "=" * 50)
print("测试完成")
print("=" * 50)
