import assert from 'node:assert/strict'
import test from 'node:test'
import { availablePanels, isReviewPanel, projectOption, templateChoices } from '../src/utils/generationCatalog.ts'

const sample = {
  id: 'example', name: '示例项目', status: 'draft', default_template: 'v2',
  available: true, review_only: true, batch_enabled: false,
  templates: [
    { id: 'v0', label: '归档', status: 'deprecated' },
    { id: 'v1', label: '评审版', status: 'draft' },
    { id: 'v2', label: '默认版', status: 'draft' },
  ],
}

test('newly registered products and versions do not need another frontend list', () => {
  assert.deepEqual(projectOption(sample), { value: 'example', label: '示例项目（评审草稿）' })
  assert.deepEqual(templateChoices(sample), [
    { value: 'v2', label: '默认版' }, { value: 'v1', label: '评审版' },
  ])
  assert.equal(isReviewPanel({ ...sample, status: 'active' }), true)
  assert.equal(isReviewPanel({ ...sample, status: 'active', review_only: false }), false)
})

test('honor both release guards and hide projects with missing or retired defaults', () => {
  const legacy = { ...sample, id: 'old', status: 'legacy', templates: [] }
  const inputs = [sample, legacy, { ...sample, id: 'blocked', available: false },
    { ...sample, id: 'missing', default_template: 'removed' },
    { ...sample, id: 'retired', default_template: 'v0' }]
  assert.deepEqual(availablePanels(inputs, ''), [sample, legacy])
  assert.deepEqual(availablePanels(inputs, 'other; EXAMPLE, another'), [legacy])
  assert.deepEqual(templateChoices({ ...sample, available: false }), [])
})
