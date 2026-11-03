/**
 * HTML 消毒工具
 *
 * 所有 `v-html` 都必须经过这里。原因：
 * 1. 巡检报告 / 知识库文章由服务端拼接 Markdown，内容里含有实例名、慢 SQL、告警
 *    message 等**用户可控数据**，渲染前不消毒就是存储型 XSS。
 * 2. `marked` 从 v5 起不再转义原始 HTML，`v-html="marked.parse(x)"` 等价于直接
 *    插入任意 HTML。
 * 3. token 存在 localStorage，一旦 XSS 成功即可被脚本读走并外传。
 *
 * 策略：只允许 HTML profile（禁 SVG/MathML，避免 <svg onload> 一类向量），
 * 去掉 style/form/iframe 等与运维展示无关的标签。
 */
import DOMPurify from 'dompurify'

const PURIFY_CONFIG = {
  USE_PROFILES: { html: true },
  FORBID_TAGS: ['style', 'form', 'input', 'button', 'iframe', 'object', 'embed', 'link', 'meta', 'base'],
  FORBID_ATTR: ['formaction', 'xlink:href', 'srcdoc'],
  ALLOW_DATA_ATTR: false,
}

/** 消毒 HTML 片段，用于 v-html */
export function sanitizeHtml(dirty: string | null | undefined): string {
  if (!dirty) return ''
  return DOMPurify.sanitize(String(dirty), PURIFY_CONFIG)
}
