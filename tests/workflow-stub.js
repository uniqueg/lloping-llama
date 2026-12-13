// Runs workflows/pre-release-review.js with stub agents (no Claude, no
// network) and checks the pinned-docs path: its high findings reach the
// report as confirmed without an adversarial verifier, while other
// dimensions' high findings are still verified.
//
// Usage: node tests/workflow-stub.js workflows/pre-release-review.js
// (tests/smoke.sh runs it when node is installed)
'use strict'

const fs = require('fs')
const vm = require('vm')

const source = fs
  .readFileSync(process.argv[2], 'utf8')
  .replace(/^export const meta/m, 'const meta')
const labels = []
const finding = (title) => ({
  title,
  severity: 'high',
  location: 'example-org/docs:deploy/example-service.md:5',
  problem: 'pins 0.6.1',
  scenario: 'release 0.7.0',
  evidence: 'line 5',
  fix: 'docs issue',
})

async function agent(prompt, opts) {
  labels.push(opts.label)
  if (opts.label === 'scout') {
    return { summary: 's', components: [], apis: '', security: '', data: '', deployment: '', checks: '' }
  }
  if (opts.label === 'review:pinned-docs') return { findings: [finding('outdated pin')], not_checked: '' }
  if (opts.label === 'review:security') return { findings: [finding('security issue')], not_checked: '' }
  if (opts.label.startsWith('review:')) return { findings: [], not_checked: '' }
  if (opts.label.startsWith('verify:')) {
    return { verdicts: [{ index: 0, real: true, severity: 'high', reason: 'checked' }] }
  }
  return 'report'
}

async function pipeline(items, first, second) {
  return Promise.all(items.map(async (item) => second(await first(item), item)))
}

const context = {
  agent,
  pipeline,
  phase: () => {},
  log: () => {},
  args: { repo: '/w/example-service', context: 'release 0.7.0' },
}
vm.createContext(context)
const run = new vm.Script(`(async () => {\n${source}\n})()`).runInContext(context)

run.then((result) => {
  const problems = []
  if (labels.includes('verify:pinned-docs')) problems.push('pinned-docs findings went to a verifier')
  if (!labels.includes('verify:security')) problems.push('security findings skipped the verifier')
  const titles = result.confirmed.map((f) => `${f.dimension}:${f.title}`).sort()
  if (titles.join(',') !== 'pinned-docs:outdated pin,security:security issue') {
    problems.push(`confirmed: ${titles.join(',')}`)
  }
  if (problems.length) {
    console.error(problems.join('\n'))
    process.exit(1)
  }
}, (error) => {
  console.error(error)
  process.exit(1)
})
