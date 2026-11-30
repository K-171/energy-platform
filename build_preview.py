"""Generate a portable, captured UI preview using the real Python engine.

Run after the frontend production build. No server or network is required.
"""
import base64
import json
import re
import sys
from datetime import datetime,timedelta
from pathlib import Path
ROOT=Path(__file__).resolve().parent
sys.path.insert(0,str(ROOT/'backend'))
from app import store
from app.main import dashboard,calendar_rules
from app.pdf import make_pdf
from app.engine import CASA

store.init_db();store.seed_demo()
today=datetime.now(CASA).date()
ranges=[(today,today),(today-timedelta(days=6),today),(today.replace(day=1),today),(today-timedelta(days=59),today)]
reports,pdfs={},{}
for a,b in ranges:
    key=f'{a}:{b}'
    view=dashboard('demo',a,b)
    reports[key]=view
    pdfs[key]=base64.b64encode(make_pdf(view['selected'],'FE-APERÇU-'+str((b-a).days+1)+'J')).decode()
payload={'reports':reports,'pdfs':pdfs,'calendar':calendar_rules(),'today':str(today)}
dist=ROOT/'frontend'/'dist'
html=(dist/'index.html').read_text(encoding='utf-8')
# Inline scripts stay modules: like Vite's external module they are deferred
# until <div id="root"> has been parsed (a classic inline script in <head>
# would run first and React would find no container).
for js in (dist/'assets').glob('*.js'):
    html=re.sub(r'<script type="module"[^>]*src="/assets/'+re.escape(js.name)+r'"></script>',lambda _: '<script type="module">'+js.read_text(encoding='utf-8').replace('</script','<\\/script')+'</script>',html)
for css in (dist/'assets').glob('*.css'):
    html=re.sub(r'<link rel="stylesheet"[^>]*href="/assets/'+re.escape(css.name)+r'">',lambda _:'<style>'+css.read_text(encoding='utf-8')+'</style>',html)
# The captured data must exist before the application module evaluates.
html=html.replace('<script type="module">', '<script>window.__FORGE_PREVIEW__='+json.dumps(payload,default=str,ensure_ascii=False).replace('</','<\\/')+';</script><script type="module">',1)
if 'window.__FORGE_PREVIEW__' not in html or '<script type="module">' not in html:
    raise SystemExit('Aperçu non généré : script de l’application introuvable dans frontend/dist/index.html.')
html=html.replace('href="/favicon.svg"','href="data:image/svg+xml,%3Csvg xmlns=\'http://www.w3.org/2000/svg\' viewBox=\'0 0 30 30\'%3E%3Ctext y=\'24\' font-size=\'25\'%3E⚡%3C/text%3E%3C/svg%3E"')
(ROOT/'Forge-Energie-Preview.html').write_text(html,encoding='utf-8')
print('Portable preview generated, including four captured periods and their PDFs.')
