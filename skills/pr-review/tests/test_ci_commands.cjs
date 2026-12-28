"use strict"

const assert = require("node:assert/strict")
const path = require("node:path")
const { spawnSync } = require("node:child_process")

const scanner = path.resolve(__dirname, "../scripts/engine/parts/ci-commands.cjs")
let count = 0
function inspect(text) {
  const result = spawnSync(process.execPath, ["--no-warnings", scanner], {
    input: JSON.stringify({ text }), encoding: "utf8", timeout: 5000,
  })
  assert.equal(result.status, 0)
  assert.equal(result.stderr, "")
  assert(!result.stdout.includes("secret_example"))
  count++
  return JSON.parse(result.stdout)
}
function steps(...lines) {
  return inspect(["on: pull_request", "jobs:", "  test:", "    steps:",
    ...lines.map((s) => "      - run: " + s)].join("\n"))
}
function block(...lines) {
  return steps("|\n" + lines.map((s) => "          " + s).join("\n"))
}
const select = (result) => result.commands.map((r) => [r.kind, r.dirs, r.mode, r.line])
const modes = (result) => result.commands.map((r) => r.mode)

const init = block('set -euo pipefail', 'for dir in infra/one "infra/two"; do',
  '  echo "terraform -chdir=$dir init"', '  terraform -chdir="$dir" init -input=false # -lockfile=readonly', 'done')
assert.deepEqual(init, {
  commands: [{ job: "test", kind: "terraform", dirs: ["infra/one", "infra/two"], line: 9, mode: "write" }],
  warnings: [],
})
assert.deepEqual(select(block('terraform init \\', ' -backend=false -lockfile="readonly"',
  "terraform -chdir='./alpha' init -lockfile readonly", "terraform -chdir=beta init -lockfile=$mode")), [
  ["terraform", ["."], "frozen", 6], ["terraform", ["alpha"], "frozen", 8], ["terraform", ["beta"], "unknown", 9],
])
assert.deepEqual(select(steps("npm ci --ignore-scripts", "npm install --no-audit",
  "npm --prefix app i --no-package-lock", "npm install --prefix='nested/web'", "npm install tool",
  "npm run install", "npm install --global tool", "npm install --package-lock=false")), [
  ["npm", ["."], "frozen", 5], ["npm", ["."], "write", 6], ["npm", ["app"], "disabled", 7],
  ["npm", ["nested/web"], "write", 8], ["npm", ["."], "unknown", 9], ["npm", ["."], "unknown", 11],
  ["npm", ["."], "disabled", 12],
])

const defaults = inspect([
  "defaults:", "  run:", "    working-directory: base", "jobs:", "  checks:",
  "    defaults:", "      run:", "        working-directory: sub", "    steps:",
  '      - run: terraform -chdir="./nested" init', "      - run: npm ci", "        working-directory: web",
  "  other:", "    steps:", "      - run: npm install", '      - run: cd ../app && npm ci',
  "      - run: >-", "          terraform init", "          -lockfile=readonly",
].join("\r\n"))
assert.deepEqual(select(defaults), [
  ["terraform", ["sub/nested"], "write", 10], ["npm", ["web"], "frozen", 11],
  ["npm", ["base"], "write", 15], ["npm", ["app"], "frozen", 16], ["terraform", ["base"], "frozen", 18],
])

assert.deepEqual(modes(steps("terraform init", "git diff --exit-code -- .terraform.lock.hcl")), ["guarded"])
assert.deepEqual(modes(steps("git diff --exit-code", "terraform init")), ["write"])
assert.deepEqual(modes(steps("npm install", "git diff --exit-code -- other/package-lock.json")), ["write"])
assert.deepEqual(modes(steps("npm install", "git diff --exit-code -- package-lock.json || true")), ["write"])
assert.deepEqual(modes(steps("npm install", "git diff --quiet\n        if: always()")), ["write"])
assert.deepEqual(modes(steps("npm install", "git diff --quiet\n        continue-on-error: true")), ["write"])
assert.deepEqual(modes(steps("npm install", "git diff --quiet -- package-lock.json")), ["guarded"])
assert.deepEqual(modes(steps("terraform -chdir=web init", "git diff --quiet -- .terraform.lock.hcl")), ["write"])
assert.deepEqual(modes(block("for i in a b; do", "terraform -chdir=$i init", "done",
  "git diff --exit-code -- a/.terraform.lock.hcl")), ["write"])
assert.deepEqual(modes(block("for i in a b; do", "terraform -chdir=$i init", "done",
  "git diff --exit-code -- a/.terraform.lock.hcl b/.terraform.lock.hcl")), ["guarded"])
assert.deepEqual(modes(inspect([
  "jobs:", "  first:", "    steps:", "      - run: terraform init", "  second:",
  "    steps:", "      - run: git diff --exit-code",
].join("\n"))), ["write"])

assert.equal(block("# npm install", "echo 'terraform init; npm install'", "echo secret_example",
  "printf '%s' 'npm ci'", "npm run build", "terraform validate", "cat <<'EOF'", "npm install", "EOF").commands.length, 0)
assert.deepEqual(modes(block("TF_CLI_ARGS_init=-lockfile=readonly terraform init", "npm_config_package_lock=no npm install")),
  ["unknown", "unknown"])
const dynamic = block('terraform -chdir="$unknown" init', 'cd ../../tmp && npm ci')
assert.deepEqual(dynamic.commands.map((r) => r.dirs), [[], []])
assert.equal(dynamic.warnings.length, 2)
assert.deepEqual(select(block('terraform -chdir="$GITHUB_WORKSPACE/project" init')), [
  ["terraform", ["project"], "write", 6],
])
assert.deepEqual(modes(steps("npm install", "false && git diff --exit-code")), ["write"])
assert.deepEqual(modes(block("npm i", "set +e", "git diff --exit-code")), ["write"])
assert.deepEqual(modes(block("export TF_CLI_ARGS_init='-lockfile=readonly'", "terraform init")), ["unknown"])
assert.deepEqual(modes(block("for stage in east west; do", 'terraform -chdir="roots/$stage" init',
  'git diff --exit-code -- "roots/$stage/.terraform.lock.hcl"', "done")), ["guarded"])
const matrix = inspect([
  "jobs:", "  test:", "    strategy:", "      matrix:", "        zone: [east, west]",
  "    steps:", "      - run: terraform init", "        working-directory: roots/${{ matrix.zone }}",
  '      - run: terraform -chdir="roots/${{ matrix.zone }}" init -lockfile=readonly',
].join("\n"))
assert.deepEqual(select(matrix), [
  ["terraform", ["roots/east", "roots/west"], "write", 7],
  ["terraform", ["roots/east", "roots/west"], "frozen", 9],
])
assert.deepEqual(steps('terraform -chdir="${{ secrets.secret_example }}" init').commands[0].dirs, [])
for (const bad of ["", "jobs: [bad", "jobs: {a: !tag secret_example}", "jobs: {a: [], a: []}",
  "jobs: {a: {steps: [*alias]}}"]) {
  const result = inspect(bad)
  assert.equal(result.commands.length, 0)
  assert(result.warnings.length > 0)
}
console.log("OK " + count + " synthetic workflows")
