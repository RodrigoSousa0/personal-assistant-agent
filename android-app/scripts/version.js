'use strict';
// Maps a release tag vMAJOR.MINOR.PATCH to the Android versionCode (monotonic) and versionName.
// Minor and patch stay below 100 so the code never collides with a later release.
function fromTag(tag) {
  const m = /^v(\d+)\.(\d{1,2})\.(\d{1,2})$/.exec(tag);
  if (!m) return null;
  const code = Number(m[1]) * 10000 + Number(m[2]) * 100 + Number(m[3]);
  return code >= 1 ? { code, name: `${m[1]}.${m[2]}.${m[3]}` } : null;
}

module.exports = fromTag;

if (require.main === module) {
  const v = fromTag(process.argv[2] || '');
  if (!v) {
    console.error(`release tag "${process.argv[2] || ''}" is not vMAJOR.MINOR.PATCH (minor and patch 0-99)`);
    process.exit(1);
  }
  console.log(`JOHN_VERSION_CODE=${v.code}\nJOHN_VERSION_NAME=${v.name}`);
}
