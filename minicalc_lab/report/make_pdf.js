// Renders report.html to report.pdf (A4, header and page numbers).
const { chromium } = require('playwright');
(async () => {
  const b = await chromium.launch(); const p = await b.newPage();
  await p.goto('file://' + __dirname + '/report.html', { waitUntil: 'networkidle' });
  await p.pdf({ path: __dirname + '/report.pdf', format: 'A4', printBackground: true, displayHeaderFooter: true,
    headerTemplate: '<div style="font-size:8px;width:100%;padding:0 17mm;color:#666">Compiler Design &mdash; Lab: Attribute Grammars</div>',
    footerTemplate: '<div style="font-size:8px;width:100%;text-align:center;color:#666"><span class=pageNumber></span> / <span class=totalPages></span></div>',
    margin: { top: '18mm', bottom: '16mm', left: '17mm', right: '17mm' } });
  await b.close();
})();
