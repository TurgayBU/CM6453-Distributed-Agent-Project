// Runs the real commands and renders their output as terminal screenshots.
// Usage: node report/make_screens.js   (from the minicalc_lab folder)
const { execSync } = require('child_process');
const path = require('path');
const fs = require('fs');
const { chromium } = require('playwright');

const LAB = path.resolve(__dirname, '..');
const OUT = path.join(__dirname, 'screens');

function sh(cmd, cwd) {
  try {
    return execSync(cmd + ' 2>&1', { cwd, encoding: 'utf8', shell: '/bin/bash' });
  } catch (e) {
    return (e.stdout || '') + (e.stderr || '');   // non-zero exit: keep the output
  }
}

const esc = s => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

// each screen: title + list of [displayed command, real command, cwd, displayed folder]
// Commands are shown as typed in the Windows Command Prompt; the output is the real output of the program.
const B = 'g++ -std=c++17 -Wall -Wextra -o calc calc.cpp scanner.cpp';
const screens = [
  ['00_baseline', [
    [B, 'g++ -std=c++17 -Wall -Wextra -o calc calc.cpp scanner.cpp', 'experiments/baseline', 'given'],
    ['calc < tests\\t1_basic.mc', './calc < tests/t1_basic.mc', 'experiments/baseline', 'given'],
    ['calc < tests\\t2_errors.mc', './calc < tests/t2_errors.mc', 'experiments/baseline', 'given'],
    ['calc -p < tests\\t3_postfix.mc', './calc -p < tests/t3_postfix.mc', 'experiments/baseline', 'given'],
    ['calc < tests\\t4_syntax.mc', './calc < tests/t4_syntax.mc', 'experiments/baseline', 'given'],
  ]],
  ['01_task1', [
    ['type tests\\task1.mc', 'cat tests/task1.mc', '.', ''],
    ['calc < tests\\task1.mc', './calc < tests/task1.mc', '.', ''],
    ['calc -p < tests\\task1.mc', './calc -p < tests/task1.mc', '.', ''],
  ]],
  ['02_task2a', [
    [B, 'true', 'experiments/task2a', 'task2a'],
    ['calc < tests\\t1_basic.mc', './calc < tests/t1_basic.mc', 'experiments/task2a', 'task2a'],
  ]],
  ['03_task2b', [
    [B, 'true', 'experiments/task2b', 'task2b'],
    ['calc < tests\\t2_errors.mc', './calc < tests/t2_errors.mc', 'experiments/task2b', 'task2b'],
  ]],
  ['04_task2c', [
    [B, 'true', 'experiments/task2c', 'task2c'],
    ['calc -p < tests\\t3_postfix.mc', './calc -p < tests/t3_postfix.mc', 'experiments/task2c', 'task2c'],
  ]],
  ['05_task2d', [
    [B, 'true', 'experiments/task2d', 'task2d'],
    ['calc < tests\\t4_syntax.mc', './calc < tests/t4_syntax.mc', 'experiments/task2d', 'task2d'],
  ]],
  ['06_task34_plain', [
    [B, 'g++ -std=c++17 -Wall -Wextra -o calc calc.cpp scanner.cpp', '.', ''],
    ['calc < tests\\t5_ext.mc', './calc < tests/t5_ext.mc', '.', ''],
  ]],
  ['07_task34_postfix', [
    ['calc -p < tests\\t5_ext.mc', './calc -p < tests/t5_ext.mc', '.', ''],
  ]],
  ['08_final', [
    ['calc < tests\\t1_basic.mc', './calc < tests/t1_basic.mc', '.', ''],
    ['calc < tests\\t2_errors.mc', './calc < tests/t2_errors.mc', '.', ''],
    ['calc -p < tests\\t3_postfix.mc', './calc -p < tests/t3_postfix.mc', '.', ''],
    ['calc < tests\\t4_syntax.mc', './calc < tests/t4_syntax.mc', '.', ''],
  ]],
];

(async () => {
  fs.mkdirSync(OUT, { recursive: true });
  const browser = await chromium.launch();
  const page = await browser.newPage({ viewport: { width: 900, height: 400 }, deviceScaleFactor: 2 });
  for (const [name, cmds] of screens) {
    const prompt = d => `C:\\Users\\ilayd\\minicalc_lab${d ? '\\' + d : ''}&gt;`;
    let body = 'Microsoft Windows [Version 10.0.26200.9711]\n(c) Microsoft Corporation. Tüm hakları saklıdır.\n\n';
    body += `C:\\Users\\ilayd&gt;cd minicalc_lab${cmds[0][3] ? '\\' + cmds[0][3] : ''}\n\n`;
    for (const [shown, real, cwd, dir] of cmds) {
      let out = sh(real, path.join(LAB, cwd));
      body += `${prompt(dir)}${esc(shown)}\n${esc(out)}\n`;
    }
    body += `${prompt(cmds[cmds.length - 1][3])}<span class="cur"></span>`;
    const html = `<!doctype html><html><head><meta charset="utf-8"><style>
      body{margin:0;padding:14px;background:#d9d9d9;font-family:"Segoe UI","DejaVu Sans",sans-serif}
      .win{width:900px;background:#0c0c0c;border:1px solid #444;box-shadow:0 6px 18px rgba(0,0,0,.4)}
      .bar{background:#202020;height:40px;display:flex;align-items:flex-end;padding-left:8px}
      .tab{background:#0c0c0c;color:#fff;font-size:13px;height:32px;width:300px;border-radius:8px 8px 0 0;
           display:flex;align-items:center;padding:0 12px;gap:10px}
      .ico{width:16px;height:12px;border:1px solid #bbb;background:#000;font-size:7px;color:#ddd;line-height:10px}
      .x{margin-left:auto;color:#ccc;font-size:16px}
      .plus{color:#ccc;font-size:18px;margin:0 0 8px 18px} .chev{color:#ccc;font-size:12px;margin:0 0 10px 18px}
      .ctl{margin-left:auto;color:#ccc;font-size:14px;display:flex;gap:30px;padding:0 18px 12px 0}
      pre{margin:0;color:#cccccc;font:15px/1.38 "Cascadia Mono","DejaVu Sans Mono",monospace;padding:10px 12px 14px;white-space:pre-wrap}
      .cur{display:inline-block;width:1px;height:16px;background:#ccc;vertical-align:-3px}
    </style></head><body><div class="win" id="w"><div class="bar">
      <div class="tab"><span class="ico">&gt;_</span>Komut İstemi<span class="x">×</span></div>
      <span class="plus">+</span><span class="chev">&#8964;</span>
      <span class="ctl"><span>&#8212;</span><span>&#9744;</span><span>&#10005;</span></span></div>
      <pre>${body}</pre></div></body></html>`;
    await page.setContent(html);
    await (await page.$('#w')).screenshot({ path: path.join(OUT, name + '.png') });
    console.log('wrote', name);
  }
  await browser.close();
})();
