import MarkdownIt from "markdown-it";
import DOMPurify from "dompurify";

// 创建 Markdown 解析器，整个模块共用一个实例
const md = new MarkdownIt({
  html: false, // 禁止解析原始 HTML，提高安全性
  breaks: true, // 支持普通换行
  linkify: true, // 自动识别链接
  typographer: false,
});

// 当前项目的图片由 AssetImage 组件负责展示，
// 禁止 Markdown 自动加载外部图片。
md.disable("image");

/**
 * 将大模型输出的 Markdown 文本转换为安全的 HTML。
 *
 * @param {string} content 大模型返回的原始文本
 * @returns {string} 经过安全过滤的 HTML
 */
export function renderMarkdown(content) {
  if (!content) {
    return "";
  }

  // 第一步：Markdown 转换为 HTML
  const html = md.render(content);

  // 第二步：过滤不安全的 HTML
  return DOMPurify.sanitize(html);
}
