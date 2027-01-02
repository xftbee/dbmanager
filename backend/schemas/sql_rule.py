from pydantic import BaseModel
from typing import Any, Dict, Optional, List
from datetime import datetime


class SqlRuleCreate(BaseModel):
    name: str
    match_type: str = "regex"           # regex / keyword / no_where / any
    pattern: Optional[str] = None
    applies_to_type: Optional[str] = None   # 逗号分隔，空=不限
    action: str = "pass"                # block / require_approval / warn / pass
    severity: str = "LOW"               # CRITICAL / HIGH / MEDIUM / LOW
    statement_type: Optional[str] = None
    scope_type: str = "global"          # global / db_type / instance
    scope_value: Optional[str] = None
    description: Optional[str] = None
    suggestion: Optional[str] = None
    priority: int = 100
    enabled: int = 1


class SqlRuleUpdate(BaseModel):
    name: Optional[str] = None
    match_type: Optional[str] = None
    pattern: Optional[str] = None
    applies_to_type: Optional[str] = None
    action: Optional[str] = None
    severity: Optional[str] = None
    statement_type: Optional[str] = None
    scope_type: Optional[str] = None
    scope_value: Optional[str] = None
    description: Optional[str] = None
    suggestion: Optional[str] = None
    priority: Optional[int] = None
    enabled: Optional[int] = None


class SqlRuleResponse(BaseModel):
    id: int
    name: str
    code: Optional[str]
    enabled: int
    match_type: str
    pattern: Optional[str]
    applies_to_type: Optional[str]
    action: str
    severity: str
    statement_type: Optional[str]
    scope_type: str
    scope_value: Optional[str]
    description: Optional[str]
    suggestion: Optional[str]
    priority: int
    is_builtin: int
    hit_count: int
    last_hit_at: Optional[datetime]
    created_by: Optional[int]
    created_at: Optional[datetime]
    updated_at: Optional[datetime]

    class Config:
        from_attributes = True


class SqlRuleTestRequest(BaseModel):
    sql: str
    instance_id: Optional[int] = None
    db_type: Optional[str] = None
    #: 传入该 id 表示「按这条规则的临时改动试跑」，不落库 —— 调规则时最需要的
    #: 就是「改这个值会发生什么」，每次都要先保存再看结果会把规则库搞脏
    draft: Optional[SqlRuleCreate] = None


class RuleHitItem(BaseModel):
    rule_id: Optional[int]
    code: str
    name: str
    action: str
    severity: str
    description: Optional[str]
    suggestion: Optional[str]
    scope_type: str
    scope_value: Optional[str]
    is_builtin: bool
    statement_index: int
    matched_type: str


class SqlRuleTestResponse(BaseModel):
    sql_type: str
    risk_level: str
    action: str
    blocked: bool
    needs_approval: bool
    hits: List[RuleHitItem]
    fallback_used: bool
    normalized: str
    statement_count: int


class SqlAuditFile(BaseModel):
    """CI 批量审核的一个文件（.sql 脚本或 MyBatis mapper XML）。"""
    filename: Optional[str] = None
    content: str
    #: auto / sql / mybatis；为空时按扩展名与内容自动识别
    kind: Optional[str] = None


class SqlRuleAuditRequest(BaseModel):
    """批量只读 SQL 审核（issue #13）。"""
    sqls: List[str] = []
    files: List[SqlAuditFile] = []
    db_type: Optional[str] = None
    instance_id: Optional[int] = None
    #: json（结构化逐条结果） / summary（仅摘要文本）
    format: str = "json"


class SqlRuleAuditItem(BaseModel):
    source: str
    kind: Optional[str] = None
    statement_id: Optional[str] = None
    statement_index: int
    sql_preview: str
    sql_type: str
    action: str
    risk_level: str
    hits: List[Dict[str, Any]] = []
    error: Optional[str] = None


class SqlRuleAuditResponse(BaseModel):
    format: str
    overall_action: str
    summary: Dict[str, Any]
    summary_text: str
    sources: List[Dict[str, Any]] = []
    items: List[SqlRuleAuditItem] = []
