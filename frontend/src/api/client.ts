// 强类型 API 客户端（Phase 2 Slice 2.3）
//
// 唯一真源是后端导出的 OpenAPI：`npm run gen:api` 重新生成
// `src/api/generated/schema.d.ts`，本文件只做三件事：
//   1. 把生成 schema 暴露成可读别名（ApiPaths / ApiSchemas / ApiJsonResponse）；
//   2. 在 apiFetch 外面包一层强类型 JSON 请求 —— Bearer token 注入与 423
//      应用锁拦截都留在 apiFetch 里，这里绝不另写一份 fetch 绕过它；
//   3. 把非 2xx 的响应体整理成 ApiError（优先取后端 error 文案）。
//
// 为什么还要 ApiEnvelope：生成 schema 里不少条目是 `Record<string, unknown>`
// （后端结构动态，例如 DiaryListResponse.diaries），而界面组件需要更具体的字段。
// 于是用 `ApiEnvelope<'DiaryListResponse', { diaries?: DiaryEntry[] }>` 把
// 「生成外壳」与「视图收窄」叠起来：外壳字段永远跟着 OpenAPI 走，条目字段由
// 前端视图类型决定，vue-tsc 严格模式下零断言、零 any。
import type { components, paths } from './generated/schema'
import { apiFetch } from './index'

/** 生成 schema 里的全部路径。 */
export type ApiPaths = paths

/** 生成 schema 里的全部组件，即 `components['schemas']`。 */
export type ApiSchemas = components['schemas']

/** 某个路径 + 方法在 200 响应里的 JSON 体类型（没有则 unknown）。 */
export type ApiJsonResponse<P extends keyof ApiPaths, M extends keyof ApiPaths[P]> =
  ApiPaths[P][M] extends { responses: { 200: { content: { 'application/json': infer Body } } } }
    ? Body
    : unknown

/** 某个路径 + 方法在请求体里的 JSON 类型（没有请求体则 never）。 */
export type ApiRequestBody<P extends keyof ApiPaths, M extends keyof ApiPaths[P]> =
  ApiPaths[P][M] extends { requestBody: { content: { 'application/json': infer Body } } }
    ? Body
    : never

/**
 * 响应外壳 = 生成 schema ∧ 视图收窄。
 * 第二个参数只补「生成 schema 里不透明」的字段（条目数组、嵌套对象）。
 */
export type ApiEnvelope<K extends keyof ApiSchemas, View extends object = object> =
  ApiSchemas[K] & View & {
    /** 后端软失败（HTTP 200 + ok=false）时携带的错误文案。 */
    error?: string
  }

/** 非 2xx 统一错误：status 供调用方做 404/423/429 分支，detail 是后端文案。 */
export class ApiError extends Error {
  readonly status: number
  readonly detail: string
  readonly body: unknown

  constructor(status: number, detail: string, body?: unknown) {
    super(detail || `HTTP ${status}`)
    this.name = 'ApiError'
    this.status = status
    this.detail = detail
    this.body = body
  }
}

/**
 * 从任意响应体里取后端错误文案。
 * 依次尝试 `error`（本项目约定）、`detail`（FastAPI HTTPException）与
 * `message`；`detail` 是校验错误数组时取第一条的 msg。
 */
export function errorDetail(body: unknown): string {
  if (typeof body === 'string') return body.trim()
  if (!body || typeof body !== 'object') return ''
  const record = body as Record<string, unknown>
  for (const key of ['error', 'detail', 'message']) {
    const value = record[key]
    if (typeof value === 'string' && value.trim()) return value.trim()
    if (Array.isArray(value)) {
      const first = value[0] as { msg?: unknown } | undefined
      if (first && typeof first.msg === 'string' && first.msg.trim()) return first.msg.trim()
    }
  }
  return ''
}

/** 把任意异常翻成用户可读文案（ApiError 优先用后端文案，其次用调用方默认文案）。 */
export function apiMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.detail || fallback
  if (error instanceof Error && error.message) return error.message
  return fallback
}

/** `.catch(reraise('读取失败'))`：把非 2xx 收敛成调用方约定的中文文案。 */
export function reraise(fallback: string): (error: unknown) => never {
  return (error: unknown): never => {
    throw new Error(apiMessage(error, fallback))
  }
}

/** 解析响应体；204 / 空响应体返回 undefined 而不是抛错。 */
async function readJson(response: Response): Promise<unknown> {
  try {
    return await response.json()
  } catch {
    return undefined
  }
}

/** 发请求并返回强类型 JSON；非 2xx 抛 ApiError（423/429/404 都能拿到 status）。 */
export async function apiJson<T>(url: string, init?: RequestInit): Promise<T> {
  const response = await apiFetch(url, init)
  const body = await readJson(response)
  if (!response.ok) throw new ApiError(response.status, errorDetail(body), body)
  return (body === undefined ? {} : body) as T
}

/** 组装请求体：JSON 自动 stringify，FormData/Blob/URLSearchParams 原样透传。 */
function requestInit(method: string, payload: unknown, init?: RequestInit): RequestInit {
  const headers = new Headers(init?.headers)
  let body: RequestInit['body'] = init?.body ?? null
  if (payload !== undefined) {
    const raw = typeof payload === 'string' || payload instanceof FormData
      || payload instanceof Blob || payload instanceof URLSearchParams
    body = raw ? (payload as RequestInit['body']) : JSON.stringify(payload)
    if (!raw && !headers.has('Content-Type')) headers.set('Content-Type', 'application/json')
  }
  return { ...init, method, headers, body }
}

export function apiGet<T>(url: string, init?: RequestInit): Promise<T> {
  return apiJson<T>(url, { ...init, method: 'GET' })
}

export function apiPost<T>(url: string, payload?: unknown, init?: RequestInit): Promise<T> {
  return apiJson<T>(url, requestInit('POST', payload, init))
}

export function apiPut<T>(url: string, payload?: unknown, init?: RequestInit): Promise<T> {
  return apiJson<T>(url, requestInit('PUT', payload, init))
}

export function apiPatch<T>(url: string, payload?: unknown, init?: RequestInit): Promise<T> {
  return apiJson<T>(url, requestInit('PATCH', payload, init))
}

export function apiDelete<T>(url: string, payload?: unknown, init?: RequestInit): Promise<T> {
  return apiJson<T>(url, requestInit('DELETE', payload, init))
}
