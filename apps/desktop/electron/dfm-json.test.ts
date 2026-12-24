import assert from 'node:assert/strict'
import { mkdtemp, rm, writeFile } from 'node:fs/promises'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { readJsonChunk } from './dfm-json'

test('viewer reads are bounded, share alias identity and reject invalid paths and offsets', async t => {
  const root = await mkdtemp(path.join(os.tmpdir(), 'dfm-json-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const file = path.join(root, 'scene.json')
  const payload = JSON.stringify(['a'.repeat(2 * 1024 * 1024 - 3) + '三维'])
  await writeFile(file, payload)
  const info = await readJsonChunk(file, null)
  assert.equal(info.bytes.byteLength, 0)
  const first = await readJsonChunk(root + '/child/../scene.json', 0)
  assert.equal(first.revision, info.revision)
  assert.equal(first.bytes.byteLength, 2 * 1024 * 1024)
  const second = await readJsonChunk(file, first.bytes.byteLength)
  assert.equal(second.revision, first.revision)
  assert.equal(Buffer.concat([Buffer.from(first.bytes), Buffer.from(second.bytes)]).toString(), payload)
  for (const offset of [-1, NaN, 0.5, info.size + 1]) {
    await assert.rejects(readJsonChunk(file, offset), /offset/)
  }
  await writeFile(file, '{}')
  assert.notEqual((await readJsonChunk(file, null)).revision, info.revision)
  const textPath = path.join(root, 'notes.txt')
  await writeFile(textPath, '{}')
  await assert.rejects(readJsonChunk(textPath, 0), /\.json/)
  const sensitive = path.join(root, '.env')
  await writeFile(sensitive, '{}')
  await assert.rejects(readJsonChunk(sensitive, 0), { code: 'sensitive-file' })
})
