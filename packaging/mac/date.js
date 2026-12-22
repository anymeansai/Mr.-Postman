
const { webkit } = require('playwright');
(async () => {
  const b = await webkit.launch();
  for (const how of ['focus', 'click-left', 'click-middle', 'tab', 'focus-slow', 'locator.press']) for (const start of ['', '2026-12-24']) {
    const p = await b.newPage({ viewport: { width: 800, height: 500 }, locale: 'en-US' });
    await p.setContent(`<p style="padding:40px"><input id="a"><input type="date" id="d" value="${start}" style="font-size:18px;width:260px"></p>`);
    await p.evaluate(() => { window.log = []; for (const k of ['keydown', 'input', 'change', 'focus']) d.addEventListener(k, e => log.push(k + (e.key ? ':' + e.key : '') + '=' + d.value)); });
    if (how === 'click-left') await p.click('#d', { position: { x: 12, y: 12 } }); else if (how === 'click-middle') await p.click('#d'); else if (how === 'tab') { await p.focus('#a'); await p.keyboard.press('Tab'); } else await p.focus('#d');
    if (how === 'locator.press') for (const k of '01152027') await p.locator('#d').press(k); else await p.keyboard.type('01152027', { delay: how === 'focus-slow' ? 250 : 60 });
    console.log('DATE', how, JSON.stringify(start), await p.inputValue('#d'), 'active', await p.evaluate(() => document.activeElement.id), JSON.stringify(await p.evaluate(() => log)));
    await p.close();
  }
  await b.close();
})();
