import { uploadBundle } from './import.mjs'

const form = document.querySelector('#upload')
const address = document.querySelector('#server')
const password = document.querySelector('#password')
const fileInput = document.querySelector('#file')
const submit = document.querySelector('#submit')
const status = document.querySelector('#status')

function show(message) {
  status.textContent = message
  status.hidden = false
}

form.addEventListener('submit', async (event) => {
  event.preventDefault()
  if (submit.disabled) return
  const selection = { address: address.value, password: password.value, file: fileInput.files[0] }
  password.value = ''
  for (const field of form.elements) field.disabled = true
  show('正在导入，请保持此窗口打开……')
  try {
    const count = await uploadBundle(selection)
    if (count > 0) {
      fileInput.value = ''
      show(`已导入 ${count} 个账号。请在管理台查看账号状态。`)
    } else {
      show('没有导入任何账号，请检查文件是否包含有效的凭据。')
    }
  } catch (error) {
    show(error instanceof Error ? error.message : '导入失败。')
  } finally {
    for (const field of form.elements) field.disabled = false
  }
})
