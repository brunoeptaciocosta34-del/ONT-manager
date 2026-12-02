import os
import secrets
import sqlite3
import hashlib
import hmac
import threading
import time
import webbrowser
import sys
from contextlib import closing
from datetime import datetime
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs

ROOT = Path(__file__).resolve().parent
default_data = (Path(os.environ["LOCALAPPDATA"]) / "ONT Manager" / "dados"
                if getattr(sys, "frozen", False) else ROOT / "dados")
DATA = Path(os.environ.get("ONT_DATA", default_data))
DB = DATA / "estoque.db"
BACKUPS = DATA / "backups"
PORT = int(os.environ.get("ONT_PORT", "8765"))
ORIGIN = f"http://127.0.0.1:{PORT}"
LOCK = threading.Lock()
SESSIONS = {}
KINDS = ("Entrada", "Retirada", "Devolução")


def connect():
    db = sqlite3.connect(DB, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize():
    BACKUPS.mkdir(parents=True, exist_ok=True)
    with closing(connect()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, salt TEXT, digest TEXT, admin INTEGER);
        CREATE TABLE IF NOT EXISTS models(id INTEGER PRIMARY KEY, name TEXT UNIQUE COLLATE NOCASE, minimum INTEGER CHECK(minimum>=0));
        CREATE TABLE IF NOT EXISTS moves(id INTEGER PRIMARY KEY, model INTEGER REFERENCES models, user INTEGER REFERENCES users, kind TEXT, qty INTEGER CHECK(qty>0), note TEXT, stamp TEXT);
        CREATE TABLE IF NOT EXISTS move_requests(user INTEGER REFERENCES users, token TEXT NOT NULL, PRIMARY KEY(user,token));
        CREATE TABLE IF NOT EXISTS archived_models(model INTEGER PRIMARY KEY REFERENCES models);
        CREATE VIEW IF NOT EXISTS stock AS SELECT m.*, coalesce(sum(CASE WHEN kind='Retirada' THEN -qty ELSE qty END),0) AS balance
          FROM models m LEFT JOIN moves v ON m.id=v.model GROUP BY m.id;
        """)


def backup(manual=False):
    with LOCK:
        now = datetime.now()
        name = now.strftime("manual-%Y%m%d-%H%M%S-%f.db" if manual else "auto-%Y%m%d.db")
        target = BACKUPS / name
        if not manual and target.exists():
            return
        temp = target.with_suffix(".tmp")
        with closing(connect()) as src, closing(sqlite3.connect(temp)) as dest:
            src.backup(dest)
        temp.replace(target)
        for old in sorted(BACKUPS.glob("auto-*.db"))[:-30]:
            old.unlink()


def daily():
    while True:
        try:
            backup()
        except (OSError, sqlite3.Error) as err:
            print("Falha no backup automático:", err, flush=True)
        time.sleep(60)


def e(value):
    return escape(str(value), quote=True)


def digest(password, salt):
    return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=16384, r=8, p=1).hex()


def field(label, name, typ="text", value="", extra="required"):
    return f'<label>{label}<input name="{name}" type="{typ}" value="{e(value)}" {extra}></label>'


def form(action, body, button, csrf=""):
    if action=="move":
        body += f'<input type="hidden" name="request_id" value="{secrets.token_hex(16)}">'
    return f'<form method="post" action="/{action}"><input type="hidden" name="csrf" value="{csrf}">{body}<button>{button}</button></form>'


def integer(value, minimum=0):
    if not value.isascii() or not value.isdigit() or len(value)>9 or int(value)<minimum:
        raise ValueError("Confira a quantidade informada.")
    return int(value)


def clean(value, limit):
    value = value.strip()
    if not value or len(value)>limit:
        raise ValueError(f"Informe um nome de até {limit} caracteres.")
    return value


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        if sys.stderr is not None:
            super().log_message(format, *args)

    def send(self, status, content="", **headers):
        data = content.encode()
        self.send_response(status)
        for k,v in headers.items():
            self.send_header(k.replace("_","-"), v)
        self.send_header("Content-Type","text/html; charset=utf-8")
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("Content-Length",str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def session(self):
        jar = SimpleCookie()
        jar.load(self.headers.get("Cookie",""))
        key = jar["ont"].value if "ont" in jar else ""
        with LOCK:
            session = SESSIONS.get(key)
            if session and session[2]>time.time():
                return key, session
            SESSIONS.pop(key,None)
        return "", None

    def page(self, title, body, status=200):
        self.send(status, f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · ONT Manager</title><style>{STYLE}</style><main><header><b>ONT <span>Manager</span></b><small>v1.0</small></header><h1>{title}</h1>{body}</main></html>')

    def do_GET(self):
        if self.headers.get("Host") != ORIGIN[7:]:
            return self.send(403)
        if self.path in ("/logout", "/move"):
            return self.send(303, Location="/")
        if self.path != "/":
            return self.send(404)
        _, session = self.session()
        with closing(connect()) as db:
            if not session:
                first = not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
                title = "Criar administrador" if first else "Entrar"
                body = field("Usuário","name",extra='required maxlength="64" autocomplete="username"') + field("Senha"+(" · mínimo de 8 caracteres" if first else ""),"password","password",extra='required maxlength="256"')
                return self.page(title,"<section>"+form("setup" if first else "login",body,title)+"</section>")
            uid,csrf,_ = session
            user = db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            admin = user["admin"]
            models = db.execute("SELECT * FROM stock WHERE id NOT IN (SELECT model FROM archived_models) ORDER BY name").fetchall()
            low = [m for m in models if m["balance"]<=m["minimum"]]
            body = '<div class="bar">'+e(user["name"])+(" · Administrador" if admin else " · Técnico")+form("logout","","Sair",csrf)+'</div>'
            body += '<div class="metrics"><article>Unidades disponíveis<strong>'+str(sum(m["balance"] for m in models))+'</strong></article><article>Modelos em estoque baixo<strong>'+str(len(low))+'</strong></article></div>'
            rows = "".join(f'<tr><td>{e(m["name"])}</td><td>{m["balance"]}</td><td>{m["minimum"]}</td><td>'+('⚠ Estoque baixo' if m in low else 'Normal')+'</td></tr>' for m in models)
            body += '<section><h2>Estoque atual</h2>'+ (table(["Modelo","Saldo","Mínimo","Situação"],rows) if models else "<p>Nenhum modelo cadastrado.</p>")+'</section>'
            choices = "".join(f'<option value="{m["id"]}">{e(m["name"])}</option>' for m in models)
            model = '<label>Modelo<select required name="model">'+choices+'</select></label>'
            if models:
                kinds = KINDS if admin else KINDS[1:]
                body += '<section><h2>Registrar movimentação</h2>'+form("move",model+select_kind(kinds)+field("Quantidade","qty","number","1",'required min="1"')+field("Observação","note",extra='maxlength="300"'),"Confirmar movimentação",csrf)+'</section>'
            if admin:
                body += '<section><h2>Administração</h2><details><summary>Cadastrar modelo</summary>'+form("model",field("Nome do modelo","name")+field("Estoque mínimo","minimum","number","0",'required min="0"'),"Cadastrar modelo",csrf)+'</details>'
                if models:
                    body += '<details><summary>Excluir modelo</summary>'+form("confirm-delete",model,"Revisar exclusão",csrf)+'</details>'
                archived=db.execute("SELECT m.id,m.name FROM models m JOIN archived_models a ON a.model=m.id ORDER BY m.name").fetchall()
                if archived:
                    options="".join(f'<option value="{m["id"]}">{e(m["name"])}</option>' for m in archived)
                    body += '<details><summary>Modelos arquivados</summary>'+form("restore",'<label>Modelo<select name="model">'+options+'</select></label>',"Restaurar modelo",csrf)+'</details>'
                if models:
                    body += '<details><summary>Alterar estoque mínimo</summary>'+form("minimum",model+field("Novo mínimo","minimum","number","0",'required min="0"'),"Salvar mínimo",csrf)+'</details>'
                body += '<details><summary>Cadastrar técnico</summary>'+form("user",field("Usuário","name")+field("Senha · mínimo de 8 caracteres","password","password"),"Criar técnico",csrf)+'</details><details><summary>Backups</summary><p>Cópia automática diária enquanto o sistema estiver aberto. As últimas 30 cópias automáticas são mantidas.</p>'+form("backup","","Criar backup manual",csrf)+'<p>'+e(BACKUPS)+'</p><ul>'+''.join('<li>'+e(x.name)+'</li>' for x in sorted(BACKUPS.glob("*.db"),key=lambda x:x.stat().st_mtime,reverse=True)[:5])+'</ul></details></section>'
            rows = ""
            for v in db.execute("SELECT v.*,m.name AS modelname,u.name AS actor FROM moves v JOIN users u ON u.id=v.user JOIN models m ON m.id=v.model ORDER BY v.id DESC"):
                edit = ""
                if admin and any(m["id"]==v["model"] for m in models):
                    options = "".join(f'<option value="{m["id"]}" '+("selected" if m["id"]==v["model"] else "")+f'>{e(m["name"])}</option>' for m in models)
                    edit = '<td><details><summary>Editar</summary>'+form("edit",f'<input type="hidden" name="id" value="{v["id"]}"><label>Modelo<select name="model">{options}</select></label>'+select_kind(KINDS,v["kind"])+field("Quantidade","qty","number",v["qty"],'required min="1"')+field("Observação","note",value=v["note"],extra='maxlength="300"'),"Salvar correção",csrf)+'</details></td>'
                rows += '<tr>'+''.join('<td>'+e(v[k])+'</td>' for k in ("stamp","modelname","kind","qty","actor","note"))+edit+'</tr>'
            body += '<section><h2>Histórico de movimentações</h2>'+(table(["Data","Modelo","Operação","Qtd.","Responsável","Observação"]+(["Correção"] if admin else []),rows) if rows else '<p>Nenhuma movimentação registrada.</p>')+'</section>'
            self.page("Painel de estoque",body)

    def do_POST(self):
        if self.headers.get("Host")!=ORIGIN[7:] or self.headers.get("Origin")!=ORIGIN:
            return self.send(403)
        length=int(self.headers.get("Content-Length","0"))
        if not 0<length<=16384:
            return self.send(400)
        values=parse_qs(self.rfile.read(length).decode(),keep_blank_values=True)
        def get(key):
            return values.get(key,[""])[0]
        key,session=self.session()
        action=self.path.strip("/")
        if action=="logout":
            if session and not secrets.compare_digest(session[1],get("csrf")):
                return self.send(403)
            with LOCK:
                SESSIONS.pop(key,None)
            return self.send(303,Location="/",Set_Cookie="ont=; Max-Age=0; HttpOnly; SameSite=Strict; Path=/")
        try:
            with closing(connect()) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if action in ("setup","login","user"):
                    name=clean(get("name"),64)
                    pwd=get("password")
                    if len(pwd)>256:
                        raise ValueError("Senha longa demais.")
                if action=="login":
                    row=db.execute("SELECT * FROM users WHERE name=?",(name,)).fetchone()
                    if not row or not hmac.compare_digest(row["digest"],digest(pwd,row["salt"])):
                        raise ValueError("Usuário ou senha incorretos.")
                    token=secrets.token_urlsafe(32)
                    with LOCK:
                        SESSIONS[token]=(row["id"], secrets.token_hex(24), time.time()+43200)
                    return self.send(303,Location="/",Set_Cookie=f"ont={token}; HttpOnly; SameSite=Strict; Path=/")
                if action=="setup":
                    if db.execute("SELECT 1 FROM users").fetchone():
                        return self.send(403)
                else:
                    if not session or not hmac.compare_digest(session[1],get("csrf")):
                        return self.send(403)
                    uid=session[0]
                    admin=db.execute("SELECT admin FROM users WHERE id=?",(uid,)).fetchone()[0]
                    if action!="move" and not admin:
                        return self.send(403)
                if action in ("setup","user"):
                    if len(pwd)<8:
                        raise ValueError("Use ao menos 8 caracteres na senha.")
                    salt=secrets.token_hex(16)
                    db.execute("INSERT INTO users(name,salt,digest,admin) VALUES(?,?,?,?)",(name,salt,digest(pwd,salt),int(action=="setup")))
                elif action=="model":
                    db.execute("INSERT INTO models(name,minimum) VALUES(?,?)",(clean(get("name"),100),integer(get("minimum"))))
                elif action in ("confirm-delete","delete","restore"):
                    mid=integer(get("model"),1)
                    if action=="restore":
                        db.execute("DELETE FROM archived_models WHERE model=?",(mid,))
                    else:
                        item=db.execute("SELECT * FROM stock WHERE id=?",(mid,)).fetchone()
                        if not item:
                            raise ValueError("Modelo não encontrado.")
                        used=db.execute("SELECT count(*) FROM moves WHERE model=?",(mid,)).fetchone()[0]
                        if action=="confirm-delete":
                            detail=(f'O modelo será arquivado. Suas {item["balance"]} unidades sairão do total disponível. O histórico será preservado e você poderá restaurar o modelo.' if used else 'Este modelo não tem movimentações e será excluído definitivamente.')
                            hidden=f'<input type="hidden" name="model" value="{mid}"><input type="hidden" name="state" value="{used}/{item["balance"]}">'
                            return self.page("Excluir modelo",f'<section><h2>{e(item["name"])}</h2><p>{detail}</p>'+form("delete",hidden,"Confirmar exclusão",session[1])+'<p><a href="/">Cancelar</a></p></section>')
                        if get("state")!=f'{used}/{item["balance"]}':
                            raise ValueError("O estoque mudou. Revise a exclusão novamente.")
                        if used:
                            db.execute("INSERT OR IGNORE INTO archived_models VALUES(?)",(mid,))
                        else:
                            db.execute("DELETE FROM models WHERE id=?",(mid,))
                elif action=="minimum":
                    db.execute("UPDATE models SET minimum=? WHERE id=?",(integer(get("minimum")),integer(get("model"),1)))
                elif action in ("move","edit"):
                    kind=get("kind")
                    if kind not in (KINDS if admin else KINDS[1:]):
                        return self.send(403)
                    args=(integer(get("model"),1),kind,integer(get("qty"),1),get("note").strip())
                    if db.execute("SELECT 1 FROM archived_models WHERE model=?",(args[0],)).fetchone() or (action=="edit" and db.execute("SELECT 1 FROM moves JOIN archived_models USING(model) WHERE moves.id=?",(integer(get("id"),1),)).fetchone()):
                        raise ValueError("Restaure o modelo antes de movimentar o estoque.")
                    if len(args[3])>300:
                        raise ValueError("Limite a observação a 300 caracteres.")
                    if action=="move":
                        token=get("request_id")
                        if len(token)!=32 or any(char not in "0123456789abcdef" for char in token):
                            raise ValueError("Reabra o painel para registrar a movimentação.")
                        if not db.execute("INSERT OR IGNORE INTO move_requests VALUES(?,?)",(uid,token)).rowcount:
                            return self.send(303,Location="/")
                        db.execute("INSERT INTO moves(model,kind,qty,note,user,stamp) VALUES(?,?,?,?,?,?)",(*args,uid,datetime.now().strftime("%d/%m/%Y %H:%M")))
                    else:
                        if not db.execute("UPDATE moves SET model=?,kind=?,qty=?,note=? WHERE id=?",(*args,integer(get("id"),1))).rowcount:
                            raise ValueError("Movimentação não encontrada.")
                    if db.execute("SELECT 1 FROM stock WHERE balance<0").fetchone():
                        raise ValueError("Saldo insuficiente para essa movimentação.")
                elif action=="backup":
                    db.commit()
                    backup(True)
                else:
                    return self.send(404)
            self.send(303,Location="/")
        except (ValueError,sqlite3.IntegrityError,OSError) as err:
            message=str(err) if isinstance(err,ValueError) else ("Confira o modelo e se o nome já está cadastrado." if isinstance(err,sqlite3.IntegrityError) else "Não foi possível gravar a cópia.")
            self.page("Confira os dados",f'<p>{e(message)}</p><a href="/">Voltar ao sistema</a>',400)


def table(headings,rows):
    return '<div class="scroll"><table><thead><tr>'+''.join('<th>'+h+'</th>' for h in headings)+'</tr></thead><tbody>'+rows+'</tbody></table></div>'


def select_kind(kinds,selected=None):
    return '<label>Operação<select name="kind">'+''.join('<option '+('selected' if k==selected else '')+'>'+k+'</option>' for k in kinds)+'</select></label>'


STYLE = """
*{box-sizing:border-box}body{margin:0;background:#101010;color:#f3eee5;font:16px/1.5 'Segoe UI',sans-serif}
main{max-width:1100px;margin:auto;padding:28px 5vw 80px}header,.bar,.metrics,form{display:flex;align-items:center;gap:16px;flex-wrap:wrap}
header{border-bottom:1px solid #494035;padding-bottom:16px;justify-content:space-between}header b{font-size:23px}
span,strong,summary,a{color:#edc572}small,p,th{color:#bcb7ae}h1{font-size:clamp(30px,5vw,48px);letter-spacing:-.04em;margin:32px 0 10px}
h2{font-size:20px;margin:0 0 16px}.bar{justify-content:space-between}.metrics{margin:22px 0}
article,section{background:#1b1b1b;border:1px solid #38352f;border-radius:12px;padding:20px}
article{flex:1;min-width:175px}strong{display:block;font-size:32px}section{margin:16px 0}
form{align-items:end}label{display:grid;gap:5px;color:#d3cabb;font-size:14px}input,select,button{border-radius:6px;padding:10px;font:inherit}
input,select{background:#111;color:#fff;border:1px solid #655b4b;max-width:100%}button{background:#edc572;color:#201a10;border:0;cursor:pointer;font-weight:650}
details{padding:8px 0}summary{cursor:pointer}details form{margin-top:12px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;text-align:left}
th,td{padding:9px;border-bottom:1px solid #38352f;vertical-align:top}th{font-size:13px}td details{min-width:100px}
@media(max-width:600px){form label{width:100%}section{padding:14px}.bar form{margin-left:auto}}
"""

if __name__=="__main__":
    initialize()
    try:
        server=ThreadingHTTPServer(("127.0.0.1",PORT),Handler)
    except OSError as err:
        if getattr(err,"winerror",None)==10048:
            import http.client
            probe=http.client.HTTPConnection("127.0.0.1",PORT,timeout=3)
            try:
                probe.request("GET","/")
                if b"ONT Manager" in probe.getresponse().read(8192):
                    webbrowser.open(ORIGIN)
                    sys.exit(0)
            finally:
                probe.close()
        raise
    threading.Thread(target=daily,daemon=True).start()
    if "--abrir" in sys.argv or getattr(sys, "frozen", False):
        webbrowser.open(ORIGIN)
    server.serve_forever()
