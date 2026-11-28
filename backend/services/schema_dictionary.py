"""数据字典导出：把结构快照渲染成 HTML / CSV / Markdown。

为什么 CSV 要带 BOM
--------------------
Excel 在中文 Windows 上默认按 GBK 打开无 BOM 的 UTF-8 CSV，表名和注释会全变乱码。
`\\ufeff` 前缀是唯一能让双击直接正常的办法，代价只是文件头多三个字节。

为什么 HTML 要完全自包含
------------------------
数据字典通常是从内网环境导出来发给别人（评审、交付、审计归档）。
引用 CDN 的字体/脚本，到对方机器上要么加载不出来、要么泄露内网信息。
所以这里所有样式内联、搜索用原生 JS、零外部请求。

为什么不做 Word
---------------
`.docx` 需要 python-docx 且表格样式要逐一定义，几百张表时生成很慢。
HTML 用浏览器「另存为」或打印成 PDF 都能得到 Word 级别的可用文档，
而它本身还能搜索 —— 这是 Word 做不到的。
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from services.schema_snapshot import SchemaSnap, TableSnap, type_signature

#: 支持的导出格式
FORMATS = ("html", "csv", "markdown")


def _csv_escape(value: Any) -> str:
    return "" if value is None else str(value)


def _table_index_names(t: TableSnap, col_name: str) -> str:
    """该列参与了哪些索引，用于 CSV 的「所属索引」列。"""
    names = []
    for idx in t.indexes:
        if col_name in idx.column_names():
            names.append(idx.name)
    return ", ".join(names)


def to_csv(snap: SchemaSnap) -> str:
    """字段级 CSV（含所属索引），带 BOM 以便 Excel 直接打开。"""
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow([
        "库名", "表名", "表注释", "存储引擎", "序号", "列名", "数据类型",
        "归一化类型", "可空", "默认值", "字符集", "排序规则", "列注释",
        "自增", "生成列表达式", "所属索引",
    ])
    for t in snap.tables.values():
        for c in t.columns:
            writer.writerow([
                t.database, t.table, t.comment, t.engine or "",
                c.position, c.name, c.data_type,
                type_signature(c.data_type, snap.db_type),
                "是" if c.nullable else "否",
                _csv_escape(c.default),
                c.charset or "", c.collation or "", c.comment,
                "是" if c.auto_increment else "否",
                c.generated or "",
                _table_index_names(t, c.name),
            ])
    return "\ufeff" + buf.getvalue()


def to_markdown(snap: SchemaSnap, max_columns_per_table: int = 200) -> str:
    """Markdown 格式的字典：总览 + 每表字段表 + 索引表。"""
    lines: List[str] = []
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    lines.append(f"# 数据字典：{snap.database}")
    lines.append("")
    lines.append(f"- 数据库类型：`{snap.db_type}`")
    lines.append(f"- 实例：{snap.instance_name or snap.instance_id}")
    lines.append(f"- 表数量：{len(snap.tables)}")
    lines.append(f"- 生成时间：{now}")
    lines.append("")

    if not snap.tables:
        lines.append("> 该库没有采集到任何表。")
        if snap.errors:
            lines.append("")
            for e in snap.errors:
                lines.append(f"> 采集告警：{e}")
        return "\n".join(lines) + "\n"

    # ---- 总览 ----
    lines.append("## 表清单")
    lines.append("")
    lines.append("| 表名 | 注释 | 列数 | 索引数 | 估算行数 |")
    lines.append("| --- | --- | ---: | ---: | ---: |")
    for t in snap.tables.values():
        lines.append(
            f"| `{t.table}` | {t.comment or '-'} | {len(t.columns)} | "
            f"{len(t.indexes)} | {t.est_rows if t.est_rows is not None else '-'} |"
        )
    lines.append("")

    # ---- 每表明细 ----
    for t in snap.tables.values():
        lines.append(f"## {t.table}" + (f" —— {t.comment}" if t.comment else ""))
        lines.append("")
        meta = []
        if t.engine:
            meta.append(f"引擎 `{t.engine}`")
        if t.charset:
            meta.append(f"字符集 `{t.charset}`")
        if t.collation:
            meta.append(f"排序规则 `{t.collation}`")
        if t.est_rows is not None:
            meta.append(f"估算行数 {t.est_rows}")
        if meta:
            lines.append(" · ".join(meta))
            lines.append("")
        lines.append("| # | 列名 | 类型 | 可空 | 默认值 | 注释 |")
        lines.append("| ---: | --- | --- | :---: | --- | --- |")
        for c in t.columns[:max_columns_per_table]:
            lines.append(
                f"| {c.position} | `{c.name}` | `{c.data_type}` | "
                f"{'是' if c.nullable else '否'} | "
                f"{('`' + str(c.default) + '`') if c.default else '-'} | {c.comment or '-'} |"
            )
        if len(t.columns) > max_columns_per_table:
            lines.append(f"| … | 共 {len(t.columns)} 列，已截断 | | | | |")
        lines.append("")
        if t.indexes:
            lines.append("| 索引 | 类型 | 唯一 | 列 |")
            lines.append("| --- | --- | :---: | --- |")
            for idx in t.indexes:
                lines.append(
                    f"| `{idx.name}` | {idx.index_type} | "
                    f"{'是' if idx.unique else '否'} | `{', '.join(idx.display_columns())}` |"
                )
            lines.append("")
    return "\n".join(lines)


_HTML_STYLE = """
*{box-sizing:border-box}
body{margin:0;padding:0 32px 80px;font:14px/1.65 -apple-system,BlinkMacSystemFont,"Segoe UI",
"PingFang SC","Hiragino Sans GB","Microsoft YaHei",sans-serif;color:#111827;background:#fff}
header{padding:48px 0 28px;border-bottom:1px solid #e5e7eb}
h1{margin:0 0 8px;font-size:26px;letter-spacing:-.02em;font-weight:650}
.sub{color:#6b7280;font-size:13px}
.stats{display:flex;gap:12px;flex-wrap:wrap;margin:24px 0 8px}
.stat{flex:1 1 140px;border:1px solid #e5e7eb;border-radius:10px;padding:14px 16px;background:#fafafa}
.stat b{display:block;font-size:22px;font-weight:650;letter-spacing:-.02em}
.stat span{color:#6b7280;font-size:12px}
.toolbar{position:sticky;top:0;z-index:5;background:rgba(255,255,255,.94);
backdrop-filter:blur(8px);padding:12px 0;border-bottom:1px solid #f3f4f6;display:flex;gap:12px;align-items:center}
input[type=search]{flex:1;max-width:420px;padding:8px 12px;border:1px solid #d1d5db;
border-radius:8px;font-size:13px;outline:none}
input[type=search]:focus{border-color:#6366f1;box-shadow:0 0 0 3px rgba(99,102,241,.12)}
.toc{display:flex;flex-wrap:wrap;gap:6px;margin:20px 0 8px}
.toc a{font-size:12px;color:#374151;text-decoration:none;border:1px solid #e5e7eb;
border-radius:6px;padding:3px 9px;background:#fff}
.toc a:hover{border-color:#6366f1;color:#4f46e5}
section.table-block{margin:40px 0;padding-top:8px}
h2{font-size:17px;font-weight:640;margin:0 0 4px;letter-spacing:-.01em}
h2 code{font:600 17px/1.4 ui-monospace,SFMono-Regular,Menlo,monospace}
.meta{color:#6b7280;font-size:12px;margin-bottom:14px}
.meta code{background:#f3f4f6;padding:1px 5px;border-radius:4px;font-size:11px}
table{width:100%;border-collapse:collapse;font-size:13px;margin-bottom:16px}
th{text-align:left;font-weight:600;color:#374151;background:#f9fafb;
border-bottom:1px solid #e5e7eb;padding:8px 10px;font-size:12px;white-space:nowrap}
td{padding:8px 10px;border-bottom:1px solid #f3f4f6;vertical-align:top}
td.mono,th.mono{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:12px}
tr:hover td{background:#fafaff}
.pill{display:inline-block;padding:1px 7px;border-radius:999px;font-size:11px;
border:1px solid #e5e7eb;color:#6b7280;background:#fff}
.pill.pk{border-color:#c7d2fe;color:#4338ca;background:#eef2ff}
.pill.uq{border-color:#bbf7d0;color:#15803d;background:#f0fdf4}
.null-y{color:#9ca3af}
.null-n{color:#b45309}
.empty{color:#9ca3af;font-size:13px;padding:16px 0}
footer{margin-top:56px;padding-top:16px;border-top:1px solid #e5e7eb;color:#9ca3af;font-size:12px}
@media print{.toolbar{display:none}body{padding:0}section.table-block{page-break-inside:avoid}}
"""

_HTML_SCRIPT = """
(function(){
  var box=document.getElementById('q');
  var blocks=[].slice.call(document.querySelectorAll('section.table-block'));
  box.addEventListener('input',function(){
    var kw=box.value.trim().toLowerCase();
    blocks.forEach(function(b){
      var hit = !kw || b.dataset.search.indexOf(kw)>=0;
      b.style.display = hit ? '' : 'none';
    });
  });
})();
"""


def _esc(value: Any) -> str:
    if value is None:
        return ""
    return (str(value).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def to_html(snap: SchemaSnap, title: Optional[str] = None) -> str:
    """自包含 HTML 字典（内联样式 + 原生 JS 过滤，无任何外部请求）。"""
    doc_title = title or f"数据字典 · {snap.database}"
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    total_cols = sum(len(t.columns) for t in snap.tables.values())
    total_idx = sum(len(t.indexes) for t in snap.tables.values())

    parts: List[str] = []
    parts.append("<!DOCTYPE html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">")
    parts.append(f"<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">")
    parts.append(f"<title>{_esc(doc_title)}</title><style>{_HTML_STYLE}</style></head><body>")
    parts.append("<header>")
    parts.append(f"<h1>{_esc(doc_title)}</h1>")
    parts.append(
        f"<div class=\"sub\">{_esc(snap.db_type)} · 实例 "
        f"{_esc(snap.instance_name or snap.instance_id)} · "
        f"{_esc(snap.host)} · 生成于 {now}</div>"
    )
    parts.append("<div class=\"stats\">")
    for label, value in (("表", len(snap.tables)), ("字段", total_cols), ("索引", total_idx)):
        parts.append(f"<div class=\"stat\"><b>{value}</b><span>{label}</span></div>")
    parts.append("</div></header>")

    parts.append(
        "<div class=\"toolbar\"><input id=\"q\" type=\"search\" "
        "placeholder=\"搜索表名、字段名或注释…\"></div>"
    )

    if snap.errors:
        parts.append("<div class=\"empty\">采集告警：")
        parts.append("<br>".join(_esc(e) for e in snap.errors))
        parts.append("</div>")

    if not snap.tables:
        parts.append("<div class=\"empty\">该库没有采集到任何表，"
                     "请确认库名与账号权限。</div>")
    else:
        parts.append("<div class=\"toc\">")
        for t in snap.tables.values():
            parts.append(f"<a href=\"#t-{_esc(t.table)}\">{_esc(t.table)}</a>")
        parts.append("</div>")

    for t in snap.tables.values():
        search_blob = " ".join(
            [t.table, t.comment] + [c.name for c in t.columns]
            + [c.comment for c in t.columns] + [i.name for i in t.indexes]
        ).lower()
        parts.append(
            f"<section class=\"table-block\" id=\"t-{_esc(t.table)}\" "
            f"data-search=\"{_esc(search_blob)}\">"
        )
        parts.append(f"<h2><code>{_esc(t.table)}</code></h2>")
        bits = []
        if t.comment:
            bits.append(_esc(t.comment))
        if t.engine:
            bits.append(f"引擎 <code>{_esc(t.engine)}</code>")
        if t.charset:
            bits.append(f"字符集 <code>{_esc(t.charset)}</code>")
        if t.collation:
            bits.append(f"排序规则 <code>{_esc(t.collation)}</code>")
        if t.est_rows is not None:
            bits.append(f"估算行数 {t.est_rows}")
        parts.append(f"<div class=\"meta\">{' · '.join(bits) or '—'}</div>")

        parts.append("<table><thead><tr><th>#</th><th>字段</th><th>类型</th>"
                     "<th>可空</th><th>默认值</th><th>注释</th></tr></thead><tbody>")
        for c in t.columns:
            null_cls = "null-y" if c.nullable else "null-n"
            null_txt = "YES" if c.nullable else "NO"
            extra = ""
            if c.auto_increment:
                extra += " <span class=\"pill pk\">AUTO</span>"
            if c.generated:
                extra += " <span class=\"pill\">生成列</span>"
            parts.append(
                f"<tr><td>{c.position}</td>"
                f"<td class=\"mono\">{_esc(c.name)}{extra}</td>"
                f"<td class=\"mono\">{_esc(c.data_type)}</td>"
                f"<td class=\"{null_cls}\">{null_txt}</td>"
                f"<td class=\"mono\">{_esc(c.default) if c.default is not None else '—'}</td>"
                f"<td>{_esc(c.comment) or '—'}</td></tr>"
            )
        parts.append("</tbody></table>")

        if t.indexes:
            parts.append("<table><thead><tr><th>索引</th><th>类型</th><th>唯一</th>"
                         "<th>列</th><th>说明</th></tr></thead><tbody>")
            for idx in t.indexes:
                kind = "pk" if idx.primary else ("uq" if idx.unique else "")
                parts.append(
                    f"<tr><td class=\"mono\">{_esc(idx.name)} "
                    f"<span class=\"pill {kind}\">{'PRIMARY' if idx.primary else ('UNIQUE' if idx.unique else 'INDEX')}</span></td>"
                    f"<td class=\"mono\">{_esc(idx.index_type)}</td>"
                    f"<td>{'是' if idx.unique else '否'}</td>"
                    f"<td class=\"mono\">{_esc(', '.join(idx.display_columns()))}</td>"
                    f"<td>{_esc(idx.comment) or ('不可见' if not idx.visible else '—')}</td></tr>"
                )
            parts.append("</tbody></table>")
        parts.append("</section>")

    parts.append(
        "<footer>由 DBManager 数据字典导出生成 · 字段类型为该库原生写法 "
        "· 估算行数来自统计信息，非精确值</footer>"
    )
    parts.append(f"<script>{_HTML_SCRIPT}</script>")
    parts.append("</body></html>")
    return "".join(parts)


def export(snap: SchemaSnap, fmt: str = "html", title: Optional[str] = None) -> Dict[str, Any]:
    """按格式导出。

    Returns:
        {"content": str, "media_type": str, "filename": str}
    """
    fmt = (fmt or "html").lower()
    stamp = datetime.now().strftime("%Y%m%d-%H%M")
    base = f"dict-{snap.database}-{stamp}"
    if fmt == "csv":
        return {
            "content": to_csv(snap),
            "media_type": "text/csv; charset=utf-8",
            "filename": base + ".csv",
        }
    if fmt in ("markdown", "md"):
        return {
            "content": to_markdown(snap),
            "media_type": "text/markdown; charset=utf-8",
            "filename": base + ".md",
        }
    if fmt != "html":
        raise ValueError(f"不支持的导出格式：{fmt}（可选 {', '.join(FORMATS)}）")
    return {
        "content": to_html(snap, title),
        "media_type": "text/html; charset=utf-8",
        "filename": base + ".html",
    }
