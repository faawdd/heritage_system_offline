import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'

const platform = process.argv[2]
const built = process.argv.includes('--built')
const packageJson = JSON.parse(fs.readFileSync('package.json', 'utf8'))
const build = packageJson.build
const cleanupScript = 'electron/uninstall-user-data.sh'
const cleanupHook = 'electron/uninstaller.nsh'

function assertExecutable(filePath) {
  assert.ok(fs.existsSync(filePath), `Missing packaged cleanup helper: ${filePath}`)
  if (platform !== 'Windows') {
    assert.ok(fs.statSync(filePath).mode & 0o111, `Cleanup helper is not executable: ${filePath}`)
  }
}

function findDirectory(root, predicate) {
  for (const entry of fs.readdirSync(root, { withFileTypes: true })) {
    const entryPath = path.join(root, entry.name)
    if (entry.isDirectory() && predicate(entry.name)) return entryPath
    if (entry.isDirectory()) {
      const nested = findDirectory(entryPath, predicate)
      if (nested) return nested
    }
  }
  return ''
}

assert.ok(
  build.extraResources.some((item) => item.from === cleanupScript && item.to === 'uninstall-user-data.sh'),
  'Desktop packages must include the user-data cleanup helper'
)
assert.ok(fs.existsSync(cleanupScript), `Missing source cleanup helper: ${cleanupScript}`)

if (platform === 'Windows') {
  assert.equal(build.nsis.include, cleanupHook, 'Windows NSIS uninstaller hook is not configured')
  const hook = fs.readFileSync(cleanupHook, 'utf8')
  assert.match(hook, /\$\{ifNot\}\s+\$\{isUpdated\}/, 'Windows upgrades must preserve user data')
  if (built) {
    assertExecutable(path.join('dist-electron', 'win-unpacked', 'resources', 'uninstall-user-data.sh'))
  }
} else if (platform === 'macOS') {
  if (built) {
    const appBundle = findDirectory('dist-electron', (name) => name.endsWith('.app'))
    assert.ok(appBundle, 'No macOS app bundle was produced')
    assertExecutable(path.join(appBundle, 'Contents', 'Resources', 'uninstall-user-data.sh'))
  }
} else if (platform === 'Linux') {
  assert.equal(build.deb.afterRemove, cleanupScript, 'DEB uninstall cleanup hook is not configured')
  assert.equal(build.rpm.afterRemove, cleanupScript, 'RPM uninstall cleanup hook is not configured')
  const hook = fs.readFileSync(cleanupScript, 'utf8')
  assert.match(hook, /upgrade\|1/, 'Linux package upgrades must preserve user data')
  if (built) {
    const unpacked = findDirectory('dist-electron', (name) => name.startsWith('linux') && name.endsWith('-unpacked'))
    assert.ok(unpacked, 'No unpacked Linux app bundle was produced')
    assertExecutable(path.join(unpacked, 'resources', 'uninstall-user-data.sh'))
  }
} else {
  throw new Error(`Unsupported desktop platform: ${platform}`)
}

console.log(`Desktop cleanup support verified for ${platform}${built ? ' package' : ' configuration'}`)
