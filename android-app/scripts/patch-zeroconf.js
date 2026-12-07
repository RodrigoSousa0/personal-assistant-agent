// shortcut: capacitor-zeroconf 4.0.0's Android build script predates AGP 9 (Capacitor 9), which
// rejects `proguard-android.txt` and the old `lintOptions` block. Rewrite those two lines after
// install; drop this script when the plugin ships an AGP 9 compatible release.
'use strict';
const fs = require('node:fs');
const path = require('node:path');

const file = path.join(__dirname, '..', 'node_modules', 'capacitor-zeroconf', 'android', 'build.gradle');
const before = fs.readFileSync(file, 'utf8');
const after = before
  .replace("getDefaultProguardFile('proguard-android.txt')", "getDefaultProguardFile('proguard-android-optimize.txt')")
  .replace(/\blintOptions\s*\{/, 'lint {');
if (after !== before) fs.writeFileSync(file, after);
console.log('capacitor-zeroconf build.gradle is AGP 9 compatible');
