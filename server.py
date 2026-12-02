"""Zero-dependency B2B Equipment Catalog + PDF Docs + Dealer Cabinet (Python + SQLite)."""
from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import secrets
import sqlite3
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def hash_password(password: str, salt: str | None = None) -> str:
    s = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), s.encode('utf-8'), 120_000).hex()
    return f'{s}${dk}'


def verify_password(password: str, stored: str) -> bool:
    if '$' not in stored:
        return False
    salt, expected = stored.split('$', 1)
    actual = hash_password(password, salt).split('$', 1)[1]
    return hmac.compare_digest(actual, expected)


class PortalStore:
    def __init__(self, db_path: str = ':memory:'):
        self.db = sqlite3.connect(db_path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.tokens: dict[str, str] = {}
        self._init()

    def _init(self):
        self.db.executescript('''
            CREATE TABLE IF NOT EXISTS products (
                sku TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                category TEXT NOT NULL,
                retail_price INTEGER NOT NULL,
                dealer_price INTEGER NOT NULL,
                stock INTEGER NOT NULL DEFAULT 0,
                pdf_file TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS dealers (
                login TEXT PRIMARY KEY,
                company TEXT NOT NULL,
                pw_hash TEXT NOT NULL
            );
        ''')
        if not self.db.execute('SELECT 1 FROM products LIMIT 1').fetchone():
            self.db.executemany(
                'INSERT INTO products VALUES (?,?,?,?,?,?,?)',
                [
                    ('KM-80-50', 'Насос центробежный КМ 80-50-200', 'Насосы', 68900, 59400, 14, 'Passport_KM80-50.pdf'),
                    ('VKP-15A', 'Винтовой компрессор VKP-15 (10 бар)', 'Компрессоры', 245000, 218000, 4, 'Manual_VKP15.pdf'),
                    ('KZR-DN50', 'Клапан регулирующий КЗР DN50', 'Клапаны', 19800, 16200, 37, 'Scheme_KZR_DN50.pdf'),
                ],
            )
        if not self.db.execute('SELECT 1 FROM dealers WHERE login="dealer"').fetchone():
            self.db.execute(
                'INSERT INTO dealers VALUES (?,?,?)',
                ('dealer', 'ООО ПромДилер', hash_password('dealer123')),
            )
        self.db.commit()

    def login(self, login: str, password: str) -> dict | None:
        row = self.db.execute('SELECT * FROM dealers WHERE login=?', (login.strip(),)).fetchone()
        if not row or not verify_password(password, row['pw_hash']):
            return None
        tok = secrets.token_urlsafe(24)
        self.tokens[tok] = row['login']
        return {'token': tok, 'login': row['login'], 'company': row['company']}

    def list_products(self, *, query: str = '', category: str = '', is_dealer: bool = False) -> list[dict]:
        rows = self.db.execute('SELECT * FROM products ORDER BY sku').fetchall()
        q = query.strip().lower()
        out = []
        for r in rows:
            if category and r['category'] != category:
                continue
            if q and q not in (r['name'] + ' ' + r['sku']).lower():
                continue
            item = {
                'sku': r['sku'],
                'name': r['name'],
                'category': r['category'],
                'retail_price': r['retail_price'],
                'pdf_file': r['pdf_file'],
            }
            if is_dealer:
                item['dealer_price'] = r['dealer_price']
                item['stock'] = r['stock']
            out.append(item)
        return out

    def import_stock_csv(self, csv_text: str) -> int:
        updated = 0
        for row in csv.DictReader(io.StringIO(csv_text)):
            sku = (row.get('sku') or '').strip()
            if not sku:
                continue
            cur = self.db.execute(
                'UPDATE products SET stock=?, dealer_price=? WHERE sku=?',
                (int(row['stock']), int(row['dealer_price']), sku),
            )
            updated += cur.rowcount
        self.db.commit()
        return updated


HTML_PAGE = '''<!DOCTYPE html><html lang="ru"><head><meta charset="utf-8"><title>B2B Portal — LabDev</title>
<style>body{font-family:Segoe UI,sans-serif;background:#0b1120;color:#f1f5f9;margin:0;padding:24px}
.wrap{max-width:960px;margin:auto}.bar{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}
input,button{padding:9px 12px;border-radius:8px;border:1px solid #334155;background:#1e293b;color:#f8fafc}
button{background:#38bdf8;color:#020617;font-weight:700;cursor:pointer;border:none}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:14px}
.card{background:#111c34;border:1px solid #1e3a5f;border-radius:14px;padding:16px}</style></head>
<body><div class="wrap"><h1>B2B Каталог оборудования & ЛК Дилера</h1>
<div class="bar"><input id="q" placeholder="Поиск по артикулу или названию"><button id="auth">Войти как демо-дилер</button></div>
<div id="grid" class="grid"></div></div>
<script>let tok='';async function load(){const h=tok?{Authorization:'Bearer '+tok}:{};
const r=await fetch('/api/products?q='+encodeURIComponent(q.value),{headers:h});const d=await r.json();
grid.innerHTML=d.items.map(x=>`<div class="card"><small>${x.sku} · ${x.category}</small><h3>${x.name}</h3>
<div>Розница: <b>${x.retail_price} ₽</b></div>${x.dealer_price!==undefined?`<div>Опт: <b>${x.dealer_price} ₽</b> · Остаток: <b>${x.stock} шт.</b></div>`:'<small>Войдите как дилер для остатков</small>'}
<div style="margin-top:8px">📄 ${x.pdf_file}</div></div>`).join('');}
q.oninput=load;auth.onclick=async()=>{const r=await fetch('/api/login',{method:'POST',body:JSON.stringify({login:'dealer',password:'dealer123'})});
const d=await r.json();if(d.token){tok=d.token;auth.textContent='✅ Дилер: '+d.company;load();}};load();</script></body></html>'''


def make_server(store: PortalStore, host: str = '127.0.0.1', port: int = 8090) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_): pass
        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code); self.send_header('Content-Type', ctype)
            self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
        def _is_dealer(self) -> bool:
            auth = self.headers.get('Authorization', '')
            return auth.startswith('Bearer ') and auth[7:].strip() in store.tokens
        def do_GET(self):
            u = urlparse(self.path)
            if u.path == '/':
                return self._send(200, HTML_PAGE.encode('utf-8'), 'text/html; charset=utf-8')
            if u.path == '/api/products':
                qs = parse_qs(u.query)
                items = store.list_products(query=(qs.get('q') or [''])[0], category=(qs.get('category') or [''])[0], is_dealer=self._is_dealer())
                return self._send(200, json.dumps({'ok': True, 'dealer': self._is_dealer(), 'items': items}, ensure_ascii=False).encode('utf-8'), 'application/json')
            self._send(404, b'{"ok":false}', 'application/json')
        def do_POST(self):
            n = int(self.headers.get('Content-Length') or '0')
            raw = self.rfile.read(n).decode('utf-8', 'replace')
            if self.path == '/api/login':
                body = json.loads(raw or '{}')
                res = store.login(str(body.get('login', '')), str(body.get('password', '')))
                if not res:
                    return self._send(401, b'{"ok":false,"error":"Invalid credentials"}', 'application/json')
                return self._send(200, json.dumps({'ok': True, **res}, ensure_ascii=False).encode('utf-8'), 'application/json')
            if self.path == '/api/dealer/import-csv':
                if not self._is_dealer():
                    return self._send(403, b'{"ok":false}', 'application/json')
                cnt = store.import_stock_csv(raw)
                return self._send(200, json.dumps({'ok': True, 'updated': cnt}).encode('utf-8'), 'application/json')
            self._send(404, b'{"ok":false}', 'application/json')
    return ThreadingHTTPServer((host, port), Handler)


if __name__ == '__main__':
    srv = make_server(PortalStore('portal.sqlite3'))
    print('B2B Portal running at http://127.0.0.1:8090')
    srv.serve_forever()
