# sensitive_data_discovery.py
"""
敏感数据自动发现服务
基于列名语义 + 数据采样自动识别敏感字段
"""

import re
import asyncio
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from sqlalchemy import text


# ── 敏感字段检测规则 ──────────────────────────────────────────────────────────

@dataclass
class SensitivePattern:
    """单条敏感字段检测规则"""
    name: str                          # 规则名称
    keywords: List[str]                # 列名关键词（OR逻辑）
    sample_regex: Optional[str] = None # 数据采样正则（用于验证）
    confidence: str = "high"           # high / medium / low


SENSITIVE_PATTERNS: List[SensitivePattern] = [
    # 手机号
    SensitivePattern(
        name="手机号",
        keywords=["phone", "mobile", "tel", "telephone", "mobilephone", "cellphone", "手机", "移动电话"],
        sample_regex=r"^1[3-9]\d{9}$",
        confidence="high",
    ),
    # 身份证
    SensitivePattern(
        name="身份证",
        keywords=["idcard", "id_card", "identity", "identitycard", "id_number", "身份证号", "证件号", "证件号码", "cert_no"],
        sample_regex=r"^\d{15}$|^\d{17}[\dXx]$",
        confidence="high",
    ),
    # 银行卡
    SensitivePattern(
        name="银行卡",
        keywords=["bankcard", "bank_card", "card_no", "cardnumber", "creditcard", " debitcard", "银行卡号", "卡号"],
        sample_regex=r"^\d{16,19}$",
        confidence="high",
    ),
    # 邮箱
    SensitivePattern(
        name="邮箱",
        keywords=["email", "mail", "e_mail", "邮箱", "电子邮件"],
        sample_regex=r"^[\w\.\-]+@[\w\.\-]+\.\w+$",
        confidence="high",
    ),
    # 姓名
    SensitivePattern(
        name="姓名",
        keywords=["name", "realname", "real_name", "username", "nickname", "nick_name", "姓名", "真实姓名", "客户名", "owner_name"],
        sample_regex=None,
        confidence="medium",  # 姓名有歧义，置信度中等
    ),
    # 家庭住址
    SensitivePattern(
        name="地址",
        keywords=["address", "addr", "location", "home_address", "street", "province", "city", "district", "地址", "家庭住址", "收货地址"],
        sample_regex=None,
        confidence="medium",
    ),
    # 护照
    SensitivePattern(
        name="护照",
        keywords=["passport", "passport_no", "护照", "护照号"],
        sample_regex=r"^[A-Z]\d{8,10}$",
        confidence="high",
    ),
    # 出生日期
    SensitivePattern(
        name="出生日期",
        keywords=["birthday", "birth_date", "birthdate", "dob", "birth", "出生日期", "生日"],
        sample_regex=r"^\d{4}-\d{2}-\d{2}$",
        confidence="medium",
    ),
    # 薪资/工资
    SensitivePattern(
        name="薪资",
        keywords=["salary", "wage", "income", "bonus", "compensation", "薪资", "工资", "收入", "奖金"],
        sample_regex=None,
        confidence="high",
    ),
    # 社保号码
    SensitivePattern(
        name="社保号",
        keywords=["ssn", "social_security", "socialsecurity", "社保", "社保号", "社会保障号"],
        sample_regex=r"^\d{9,18}$",
        confidence="high",
    ),
    # 驾驶证
    SensitivePattern(
        name="驾驶证",
        keywords=["driver_license", "driving_license", "license_no", "驾驶证", "驾照"],
        sample_regex=r"^\d{15}$|^\d{17}[\dXx]$",
        confidence="medium",
    ),
    # 婚姻状况
    SensitivePattern(
        name="婚姻状况",
        keywords=["marriage", "marital", "married", "婚姻", "婚否"],
        sample_regex=None,
        confidence="medium",
    ),
    # 密码
    SensitivePattern(
        name="密码",
        keywords=["password", "passwd", "pwd", "secret", "crypt", "密码", "口令"],
        sample_regex=None,
        confidence="high",
    ),
    # IP地址（相对敏感）
    SensitivePattern(
        name="IP地址",
        keywords=["ip", "ipaddress", "ip_address", "client_ip", "remote_ip", "登录IP", "IP地址"],
        sample_regex=r"^\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}$",
        confidence="medium",
    ),
    # 银行卡CVV
    SensitivePattern(
        name="CVV",
        keywords=["cvv", "cvv2", "cvc", "security_code", "安全码", "cvv"],
        sample_regex=r"^\d{3,4}$",
        confidence="high",
    ),
    # 交易流水号
    SensitivePattern(
        name="交易流水号",
        keywords=["trade_no", "transaction_id", "order_no", "流水号", "交易号", "订单号"],
        sample_regex=None,
        confidence="low",
    ),
]


# ── 结果数据模型 ──────────────────────────────────────────────────────────────

@dataclass
class SensitiveColumn:
    """检测到的敏感列"""
    table_schema: str        # 库名
    table_name: str           # 表名
    column_name: str          # 列名
    data_type: str            # 数据类型
    sensitive_type: str       # 敏感类型（如"手机号"）
    confidence: str           # high / medium / low
    sample_values: List[str] = field(default_factory=list)  # 采样数据（脱敏后）
    has_rule: bool = False    # 是否已有脱敏规则


@dataclass
class ScanResult:
    """扫描结果"""
    instance_id: int
    database: str
    total_tables: int        # 总表数
    scanned_tables: int      # 已扫描表数
    sensitive_columns: List[SensitiveColumn]
    scanned_at: str = ""


# ── 核心发现服务 ──────────────────────────────────────────────────────────────

class SensitiveDataDiscoveryService:
    """敏感数据自动发现服务"""

    @classmethod
    async def discover(
        cls,
        executor,            # MySQLExecutor 实例
        db_name: str,
        sample_size: int = 10,
        tables_filter: Optional[List[str]] = None,  # 指定表名过滤
    ) -> ScanResult:
        """
        扫描指定数据库中的所有表，识别敏感列

        :param executor: MySQLExecutor 实例
        :param db_name: 数据库名
        :param sample_size: 每列数据采样数量
        :param tables_filter: 可选，只扫描这些表
        :return: ScanResult
        """
        # 1. 获取所有表
        tables_sql = f"""
            SELECT TABLE_NAME, TABLE_COMMENT
            FROM information_schema.TABLES
            WHERE TABLE_SCHEMA = :db_name
              AND TABLE_TYPE = 'BASE TABLE'
            ORDER BY TABLE_NAME
        """
        params = {"db_name": db_name}
        if tables_filter:
            tables_filter_quoted = "', '".join(tables_filter)
            tables_sql += f" AND TABLE_NAME IN ('{tables_filter_quoted}')"

        result = await executor.execute(db_name, tables_sql, params, fetch=True)
        tables: List[Dict[str, Any]] = result.get("rows", [])

        sensitive_columns: List[SensitiveColumn] = []
        scanned = 0

        for table_info in tables:
            table_name = table_info["TABLE_NAME"]
            table_comment = table_info.get("TABLE_COMMENT", "")

            # 2. 获取表的所有列
            cols_sql = """
                SELECT COLUMN_NAME, DATA_TYPE, COLUMN_TYPE, COLUMN_COMMENT,
                       IS_NULLABLE, COLUMN_KEY
                FROM information_schema.COLUMNS
                WHERE TABLE_SCHEMA = :db_name AND TABLE_NAME = :table_name
                ORDER BY ORDINAL_POSITION
            """
            cols_result = await executor.execute(
                db_name, cols_sql,
                {"db_name": db_name, "table_name": table_name},
                fetch=True
            )
            columns: List[Dict[str, Any]] = cols_result.get("rows", [])

            for col in columns:
                col_name_lower = col["COLUMN_NAME"].lower()
                col_name_cn = col["COLUMN_NAME"]
                col_comment = col.get("COLUMN_COMMENT", "") or ""

                # 3. 匹配敏感类型
                matched_pattern: Optional[SensitivePattern] = None
                for pattern in SENSITIVE_PATTERNS:
                    # 列名关键词匹配（英文+中文）
                    for kw in pattern.keywords:
                        if kw.lower() in col_name_lower or kw in col_comment:
                            matched_pattern = pattern
                            break
                    if matched_pattern:
                        break

                if not matched_pattern:
                    continue

                # 4. 数据采样验证（仅高置信度规则才采样）
                sample_values: List[str] = []
                if matched_pattern.sample_regex and sample_size > 0:
                    sample_values = await cls._sample_column_values(
                        executor, db_name, table_name,
                        col["COLUMN_NAME"], sample_size
                    )
                    # 验证采样数据是否匹配正则
                    if sample_values:
                        valid_count = sum(
                            1 for v in sample_values
                            if re.match(matched_pattern.sample_regex, str(v).strip())
                        )
                        # 如果样本中超过50%匹配正则，才确认
                        if valid_count < len(sample_values) * 0.5:
                            # 规则命中但数据验证不通过，降置信度
                            matched_pattern = SensitivePattern(
                                name=matched_pattern.name,
                                keywords=matched_pattern.keywords,
                                sample_regex=matched_pattern.sample_regex,
                                confidence="low"
                            )

                sensitive_columns.append(SensitiveColumn(
                    table_schema=db_name,
                    table_name=table_name,
                    column_name=col["COLUMN_NAME"],
                    data_type=col["DATA_TYPE"],
                    sensitive_type=matched_pattern.name,
                    confidence=matched_pattern.confidence,
                    sample_values=sample_values,
                    # 这里只做「零上下文」的默认值：扫描服务拿不到脱敏规则库，
                    # 由调用方（/sensitive-data/discover）在返回前用
                    # MaskingService.mark_existing_rules 统一回填。
                    has_rule=False,
                ))

            scanned += 1

        return ScanResult(
            instance_id=0,  # 由调用方填充
            database=db_name,
            total_tables=len(tables),
            scanned_tables=scanned,
            sensitive_columns=sensitive_columns,
        )

    @classmethod
    async def _sample_column_values(
        cls,
        executor,
        db_name: str,
        table_name: str,
        column_name: str,
        limit: int,
    ) -> List[str]:
        """采样列数据（脱敏处理）"""
        try:
            # 避免采样 LONGTEXT / BLOB 等超大类型
            sql = f"""
                SELECT `{column_name}` AS val
                FROM `{table_name}`
                WHERE `{column_name}` IS NOT NULL
                  AND `{column_name}` != ''
                LIMIT :limit
            """
            result = await executor.execute(
                db_name, sql, {"limit": limit}, fetch=True
            )
            rows = result.get("rows", [])
            samples = []
            for row in rows:
                raw = str(row.get("val", ""))
                # 脱敏处理
                if len(raw) > 8:
                    samples.append(raw[:3] + "***" + raw[-3:])
                else:
                    samples.append("***")
            return samples
        except Exception:
            return []

    @classmethod
    def build_masking_rule(cls, col: SensitiveColumn) -> Dict[str, Any]:
        """根据扫描结果构建脱敏规则"""
        mask_type_map = {
            "手机号": "PHONE",
            "身份证": "IDCARD",
            "银行卡": "BANKCARD",
            "邮箱": "EMAIL",
            "姓名": "NAME",
            "地址": "NAME",
            "密码": "CUSTOM",
            "CVV": "CUSTOM",
            "社保号": "CUSTOM",
            "IP地址": "CUSTOM",
        }
        mask_type = mask_type_map.get(col.sensitive_type, "CUSTOM")

        rule = {
            "rule_name": f"{col.table_name}.{col.column_name}_{col.sensitive_type}",
            "database_name": col.table_schema,
            "table_name": col.table_name,
            "column_name": col.column_name,
            "mask_type": mask_type,
            "custom_pattern": None,
            "custom_replacement": None,
        }

        if mask_type == "CUSTOM":
            regex_map = {
                "手机号": (r"1[3-9]\d{9}", f"[{col.sensitive_type}]"),
                "身份证": (r"\d{15}|\d{17}[\dXx]", f"[{col.sensitive_type}]"),
                "银行卡": (r"\d{16,19}", f"[{col.sensitive_type}]"),
                "邮箱": (r"[\w\.\-]+@[\w\.\-]+\.\w+", f"[{col.sensitive_type}]"),
                "CVV": (r"\d{3,4}", f"[{col.sensitive_type}]"),
                "社保号": (r"\d{9,18}", f"[{col.sensitive_type}]"),
                "密码": (r".+", "[密码]"),
                "IP地址": (r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}", "[IP地址]"),
            }
            if col.sensitive_type in regex_map:
                rule["custom_pattern"] = regex_map[col.sensitive_type][0]
                rule["custom_replacement"] = regex_map[col.sensitive_type][1]

        return rule
