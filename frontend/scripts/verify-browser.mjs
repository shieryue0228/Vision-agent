import assert from 'node:assert/strict'
import { randomBytes } from 'node:crypto'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { pathToFileURL } from 'node:url'

const [base, image, pdf, reportDir] = process.argv.slice(2)
const playwrightModule = process.env.VISION_PLAYWRIGHT_MODULE
if (![base, image, pdf, reportDir, playwrightModule].every(Boolean)) {
  throw new Error('Provide URL, image, PDF, output directory and VISION_PLAYWRIGHT_MODULE')
}
const { chromium } = await import(pathToFileURL(playwrightModule))
const browser = await chromium.launch({ executablePath: process.env.VISION_BROWSER_PATH, headless: true })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 } })
const errors = []
page.on('pageerror', (error) => errors.push(error.message))
const username = 'browser_' + randomBytes(7).toString('hex')
const password = randomBytes(18).toString('hex')
await mkdir(reportDir, { recursive: true })

try {
  await page.goto(base)
  await page.getByRole('link', { name: '创建账号' }).click()
  await page.getByLabel('用户名').fill(username)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '创建账号' }).click()
  await page.getByRole('heading', { name: '视觉分析工作台' }).waitFor()
  await page.screenshot({ path: join(reportDir, 'workbench.png') })

  await page.locator('.composer input[type=file]').setInputFiles(image)
  const markReference = page.getByRole('button', { name: /设为干净参考图/ })
  await markReference.waitFor()
  await markReference.click()
  assert.equal(await markReference.getAttribute('aria-pressed'), 'true')
  await markReference.click()
  assert.equal(await markReference.getAttribute('aria-pressed'), 'false')
  await page.getByLabel('对话输入').fill('先帮我去雨，然后检测车辆。')
  const stream = page.waitForResponse((response) => response.url().endsWith('/chat/stream'))
  await page.getByRole('button', { name: '发送消息' }).click()
  assert.equal((await stream).status(), 200)
  await page.getByRole('status').filter({ hasText: '执行完成' }).waitFor({ timeout: 180000 })
  await page.getByRole('button', { name: /去雨图片/ }).waitFor()
  await page.getByRole('button', { name: /检测可视化/ }).waitFor()
  await page.waitForURL('**/conversations/*')
  await page.reload()
  await page.getByRole('button', { name: '查看结果' }).waitFor()

  await page.getByRole('link', { name: '图片资源' }).click()
  await page.getByRole('heading', { name: '图片资源' }).waitFor()
  await page.getByRole('button', { name: '预览 detection.png' }).click()
  await page.getByRole('dialog').getByText(/源图片/).waitFor()
  await page.keyboard.press('Escape')

  await page.getByRole('link', { name: '知识库' }).click()
  await page.getByRole('heading', { name: '知识库' }).waitFor()
  await page.locator('input[type=file]').setInputFiles(pdf)
  await page.getByText('已入库', { exact: true }).waitFor({ timeout: 180000 })
  await page.getByRole('button', { name: '下载源文件' }).waitFor()
  await page.getByRole('button', { name: '退出登录' }).click()
  await page.getByRole('heading', { name: '登录工作台' }).waitFor()
  await page.getByLabel('用户名').fill(username)
  await page.getByLabel('密码').fill(password)
  await page.getByRole('button', { name: '登录工作台' }).click()
  await page.getByRole('heading', { name: '视觉分析工作台' }).waitFor()

  assert.deepEqual(errors, [])
  console.log('Browser verified registration, login, upload, streaming, restored history, derived images and PDF indexing.')
} finally {
  await browser.close()
}
