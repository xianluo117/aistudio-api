import assert from 'node:assert/strict'
import { createServer } from 'node:http'
import { test } from 'node:test'
import { importEndpoint, uploadBundle } from './import.mjs'

const address = 'http://localhost:8080'
const content = '[{"name":"sample","value":"synthetic-test-data"}]'
const file = new File([content], 'sample.json')

test('import URLs are loopback-only and have a fixed path', () => {
  assert.equal(importEndpoint(address), `${address}/api/accounts/import-bundle`)
  assert.equal(importEndpoint('http://127.0.0.1:9000/'), 'http://127.0.0.1:9000/api/accounts/import-bundle')
  for (const input of [
    'https://localhost:8080', 'http://localhost.example.com',
    'http://localhost@foreign.example', 'http://127.1',
    'http://localhost:8080/other', 'http://localhost/?x=y',
    'http://localhost/#x', 'http://localhost:65536', 'http://localhost:0',
  ]) assert.throws(() => importEndpoint(input), Error, input)
})

test('invalid file input is rejected before any request', async () => {
  const send = () => assert.fail('no request expected')
  for (const bad of [undefined, new File([content], 'bad.txt'), new File(['broken'], 'bad.json'), new File(['null'], 'bad.json'), { name: 'large.json', size: 16 * 1024 * 1024 + 1 }]) {
    await assert.rejects(uploadBundle({ address, password: '', file: bad }, send), /JSON|\.json|16 MiB/)
  }
})

test('posts the file content and optional password to a real local HTTP endpoint without following redirects', async (t) => {
  const received = []
  const server = createServer(async (req, res) => {
    let body = ''
    for await (const chunk of req) body += chunk.toString()
    received.push([req.method, req.url, req.headers.authorization, req.headers.cookie, body])
    if (received.length === 2) {
      res.writeHead(307, { Location: '/must-not-follow' }).end()
    } else {
      res.writeHead(200, { 'Content-Type': 'application/json' }).end('{"imported_count":1}')
    }
  })
  t.after(() => { server.closeAllConnections(); server.close() })
  await new Promise((resolve) => server.listen(0, '127.0.0.1', resolve))
  const target = `http://127.0.0.1:${server.address().port}`
  assert.equal(await uploadBundle({ address: target, password: 'test-password', file }), 1)
  await assert.rejects(uploadBundle({ address: target, password: '', file }), /未收到本机服务响应/)
  const expected = JSON.stringify({ content })
  assert.deepEqual(received, [
    ['POST', '/api/accounts/import-bundle', 'Bearer test-password', undefined, expected],
    ['POST', '/api/accounts/import-bundle', undefined, undefined, expected],
  ])
})

test('rejects authorization errors and unexpected success bodies without echoing server text', async () => {
  const params = { address, password: '', file }
  await assert.rejects(uploadBundle(params, async () => new Response(content, { status: 401 })), /^Error: 管理鉴权失败/)
  await assert.rejects(uploadBundle(params, async () => new Response(content, { status: 422 })), /^Error: 项目未能识别/)
  await assert.rejects(uploadBundle(params, async () => Response.json({ imported_count: -1 })), /不是预期/)
  assert.equal(await uploadBundle(params, async () => Response.json({ imported_count: 0 })), 0)
})
