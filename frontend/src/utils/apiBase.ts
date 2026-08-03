/**
 * API 基址工具
 *
 * 统一处理原生 fetch 请求的基础路径，使其与 axios 实例（request.ts）保持一致。
 *
 * 背景：应用在公网通过 Caddy 以 /tradingagents/ 子路径暴露，构建时注入
 * VITE_API_BASE_URL=/tradingagents。axios 实例已使用该前缀，但部分页面直接使用
 * 原生 fetch('/api/...')，缺少前缀会被反向代理路由到错误的后端，导致请求失败
 * （例如报告详情页加载失败）。所有原生 fetch 应改用 apiUrl() 拼接路径。
 */

export const API_BASE_URL: string = (import.meta.env.VITE_API_BASE_URL as string) || ''

/**
 * 将相对 API 路径拼接为带基址前缀的完整路径。
 * - 绝对 URL（http/https 开头）原样返回。
 * - 其余路径统一加上 API_BASE_URL 前缀。
 */
export function apiUrl(path: string): string {
  if (/^https?:\/\//i.test(path)) {
    return path
  }
  const normalizedPath = path.startsWith('/') ? path : `/${path}`
  return `${API_BASE_URL}${normalizedPath}`
}
