const MAX_FILE_BYTES = 16 * 1024 * 1024

export function importEndpoint(address) {
  const value = address.trim()
  // Do not normalize aliases, credentials, paths, query strings or fragments.
  if (!/^http:\/\/(?:localhost|127\.0\.0\.1)(?::[0-9]{1,5})?\/?$/i.test(value)) {
    throw new Error('请输入本机 HTTP 地址，例如 http://localhost:8080。')
  }
  let url
  try {
    url = new URL(value)
  } catch {
    throw new Error('服务端口无效。')
  }
  if (url.port === '0') throw new Error('服务端口无效。')
  return `${url.origin}/api/accounts/import-bundle`
}

export async function uploadBundle({ address, password, file }, send = fetch) {
  const endpoint = importEndpoint(address)
  if (!file || !/\.json$/i.test(file.name)) throw new Error('请选择 .json 文件。')
  if (file.size > MAX_FILE_BYTES) throw new Error('文件大小不能超过 16 MiB。')

  let content
  try {
    content = await file.text()
  } catch {
    throw new Error('无法读取所选文件，请重新选择。')
  }
  try {
    const data = JSON.parse(content)
    if (data === null || typeof data !== 'object') throw new Error()
  } catch {
    throw new Error('文件不是有效的 JSON 对象或数组。')
  }

  const headers = { 'Content-Type': 'application/json' }
  if (password.trim()) headers.Authorization = `Bearer ${password.trim()}`

  let response
  try {
    response = await send(endpoint, {
      method: 'POST',
      headers,
      body: JSON.stringify({ content }),
      credentials: 'omit',
      redirect: 'error',
      cache: 'no-store',
      signal: AbortSignal.timeout(120_000),
    })
  } catch {
    throw new Error('未收到本机服务响应（可能未启动、发生重定向或请求超时）。请先查看账号列表，再决定是否重试。')
  }
  if (response.status === 401 || response.status === 403) {
    throw new Error('管理鉴权失败，请检查 Web 管理密码。')
  }
  if (response.status === 400 || response.status === 422) {
    throw new Error('项目未能识别凭据包，请检查文件格式。')
  }
  if (!response.ok) throw new Error(`导入未完成（HTTP ${response.status}），请查看项目服务日志。`)

  const result = await response.json().catch(() => null)
  if (!Number.isSafeInteger(result?.imported_count) || result.imported_count < 0) {
    throw new Error('响应不是预期的导入结果，请检查服务地址和项目版本。')
  }
  return result.imported_count
}
