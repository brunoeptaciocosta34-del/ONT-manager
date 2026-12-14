import os
import secrets
import sqlite3
import hashlib
import hmac
import threading
import time
import webbrowser
import sys
import subprocess
import json
import ipaddress
from contextlib import closing
from datetime import datetime
from html import escape
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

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
VPN_FLAG = DATA / "acesso-4g"
VPN_ADDRESS = ""
VPN_STATUS = "Desativado"


def vpn_listener():
    global VPN_ADDRESS, VPN_STATUS
    cli = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
    listener = None
    while True:
        address = ""
        try:
            if not VPN_FLAG.exists():
                VPN_STATUS = "Desativado"
            elif not cli.is_file():
                VPN_STATUS = "Instale o Tailscale no Windows e conecte a conta."
            else:
                result = subprocess.run([str(cli), "status", "--json"], capture_output=True,
                                        timeout=5, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
                state = json.loads(result.stdout)
                if state.get("BackendState") == "Running":
                    for value in state.get("TailscaleIPs", []):
                        ip = ipaddress.ip_address(value)
                        if ip.version == 4 and ip in ipaddress.ip_network("100.64.0.0/10"):
                            address = str(ip)
                            break
                VPN_STATUS = "Conecte o Tailscale para obter o endereço."
            if address != VPN_ADDRESS and listener:
                listener.shutdown()
                listener.server_close()
                listener = None
                VPN_ADDRESS = ""
            if address and not listener:
                listener = ThreadingHTTPServer((address, PORT), Handler)
                threading.Thread(target=listener.serve_forever, daemon=True).start()
                VPN_ADDRESS = address
        except (OSError, ValueError, subprocess.SubprocessError):
            VPN_STATUS = "Confira a conexão do Tailscale e a disponibilidade da porta."
            if listener:
                listener.shutdown()
                listener.server_close()
                listener = None
            VPN_ADDRESS = ""
        time.sleep(10)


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
    def expected_host(self):
        address, port = self.server.server_address[:2]
        return f"{address}:{port}"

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
        self.send(status, f'<!doctype html><html lang="pt-BR"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{title} · ONT Manager</title><style>{STYLE}</style><main><header><b>ONT <span>Manager</span></b><small>v1.1</small></header><h1>{title}</h1>{body}</main></html>')

    def do_GET(self):
        if self.headers.get("Host") != self.expected_host():
            return self.send(403)
        url = urlsplit(self.path)
        query = parse_qs(url.query)
        if url.path in ("/logout", "/move"):
            return self.send(303, Location="/")
        if url.path != "/":
            return self.send(404)
        _, session = self.session()
        with closing(connect()) as db:
            if not session:
                first = not db.execute("SELECT 1 FROM users LIMIT 1").fetchone()
                if first and self.expected_host()!=ORIGIN[7:]:
                    return self.page("Configuração inicial", "<p>Crie o administrador no computador do estoque.</p>",403)
                title = "Criar administrador" if first else "Entrar"
                body = field("Usuário","name",extra='required maxlength="64" autocomplete="username"') + field("Senha"+(" · mínimo de 8 caracteres" if first else ""),"password","password",extra='required maxlength="256"')
                return self.page(title,"<section>"+form("setup" if first else "login",body,title)+"</section>")
            uid,csrf,_ = session
            user = db.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
            admin = user["admin"]
            models = db.execute("SELECT * FROM stock WHERE id NOT IN (SELECT model FROM archived_models) ORDER BY name").fetchall()
            low = [m for m in models if m["balance"]<=m["minimum"]]
            body = '<div class="bar">'+e(user["name"])+(" · Administrador" if admin else " · Técnico")+form("logout","","Sair",csrf)+'</div>'
            messages = {"move":"Movimentação registrada.", "edit":"Correção salva.", "model":"Modelo cadastrado.",
                        "user":"Técnico cadastrado.", "backup":"Backup criado.", "minimum":"Estoque mínimo atualizado.",
                        "restore":"Modelo restaurado.", "delete":"Modelo removido do estoque ativo.", "vpn":"Configuração de acesso atualizada."}
            notice = messages.get(query.get("ok",[""])[0])
            if notice:
                body += f'<p class="notice" role="status">{notice}</p>'
            body += '<div class="metrics"><article>Unidades disponíveis<strong>'+str(sum(m["balance"] for m in models))+'</strong></article><article>Modelos em estoque baixo<strong>'+str(len(low))+'</strong></article></div>'
            name_filter=query.get("modelo",[""])[0][:100].strip()
            search = '<form method="get" action="/#estoque">'+field("Buscar modelo","modelo","search",name_filter,'maxlength="100"')+'<button>Buscar</button><a href="/#estoque">Limpar</a></form>'
            rows = "".join(f'<tr><td>{e(m["name"])}</td><td>{m["balance"]}</td><td>{m["minimum"]}</td><td>'+('<span class="low">Estoque baixo</span>' if m in low else 'Normal')+'</td></tr>' for m in models if name_filter.casefold() in m["name"].casefold())
            body += '<section id="estoque"><h2>Estoque atual</h2>'+search+(table(["Modelo","Saldo","Mínimo","Situação"],rows) if rows else "<p>Nenhum modelo encontrado.</p>")+'</section>'
            choices = "".join(f'<option value="{m["id"]}">{e(m["name"])}</option>' for m in models)
            model = '<label>Modelo<select required name="model">'+choices+'</select></label>'
            if models:
                kinds = KINDS if admin else KINDS[1:]
                body += '<section><h2>Registrar movimentação</h2>'+form("move",model+select_kind(kinds)+field("Quantidade","qty","number","1",'required min="1"')+field("Observação","note",extra='maxlength="300"'),"Confirmar movimentação",csrf)+'</section>'
            if admin:
                body += '<section><h2>Administração</h2><details><summary>Cadastrar modelo</summary>'+form("model",field("Nome do modelo","name")+field("Estoque mínimo","minimum","number","0",'required min="0"'),"Cadastrar modelo",csrf)+'</details>'
                if models:
                    body += '<details><summary>Excluir modelo</summary>'+form("confirm-delete",model,"Revisar exclusão",csrf)+'</details>'
                if self.expected_host()==ORIGIN[7:]:
                    status=f"http://{VPN_ADDRESS}:{PORT}/" if VPN_ADDRESS else VPN_STATUS
                    enabled=VPN_FLAG.exists()
                    body+='<details><summary>Acesso pelo 4G</summary><p>'+e(status)+'</p>'+form("vpn",f'<input type="hidden" name="enabled" value="{int(not enabled)}">',"Desativar acesso" if enabled else "Ativar pela VPN",csrf)+'</details>'
                archived=db.execute("SELECT m.id,m.name FROM models m JOIN archived_models a ON a.model=m.id ORDER BY m.name").fetchall()
                if archived:
                    options="".join(f'<option value="{m["id"]}">{e(m["name"])}</option>' for m in archived)
                    body += '<details><summary>Modelos arquivados</summary>'+form("restore",'<label>Modelo<select name="model">'+options+'</select></label>',"Restaurar modelo",csrf)+'</details>'
                if models:
                    body += '<details><summary>Alterar estoque mínimo</summary>'+form("minimum",model+field("Novo mínimo","minimum","number","0",'required min="0"'),"Salvar mínimo",csrf)+'</details>'
                body += '<details><summary>Cadastrar técnico</summary>'+form("user",field("Usuário","name")+field("Senha · mínimo de 8 caracteres","password","password"),"Criar técnico",csrf)+'</details><details><summary>Backups</summary><p>Cópia automática diária enquanto o sistema estiver aberto. As últimas 30 cópias automáticas são mantidas.</p>'+form("backup","","Criar backup manual",csrf)+'<p>'+e(BACKUPS)+'</p><ul>'+''.join('<li>'+e(x.name)+'</li>' for x in sorted(BACKUPS.glob("*.db"),key=lambda x:x.stat().st_mtime,reverse=True)[:5])+'</ul></details></section>'
            rows = ""
            kind_filter=query.get("tipo",[""])[0]
            kind_filter=kind_filter if kind_filter in KINDS else ""
            condition=" WHERE v.kind=?" if kind_filter else ""
            params=(kind_filter,) if kind_filter else ()
            total=db.execute("SELECT count(*) FROM moves v"+condition,params).fetchone()[0]
            page_value=query.get("pagina",["1"])[0]
            pages=max(1,(total+24)//25)
            page_number=min(pages,max(1,int(page_value))) if page_value.isascii() and page_value.isdigit() and len(page_value)<10 else 1
            history_sql="SELECT v.*,m.name AS modelname,u.name AS actor FROM moves v JOIN users u ON u.id=v.user JOIN models m ON m.id=v.model"
            for v in db.execute(history_sql+condition+" ORDER BY v.id DESC LIMIT 25 OFFSET ?",(*params,25*(page_number-1))):
                edit = ""
                if admin and any(m["id"]==v["model"] for m in models):
                    options = "".join(f'<option value="{m["id"]}" '+("selected" if m["id"]==v["model"] else "")+f'>{e(m["name"])}</option>' for m in models)
                    edit = '<td><details><summary>Editar</summary>'+form("edit",f'<input type="hidden" name="id" value="{v["id"]}"><label>Modelo<select name="model">{options}</select></label>'+select_kind(KINDS,v["kind"])+field("Quantidade","qty","number",v["qty"],'required min="1"')+field("Observação","note",value=v["note"],extra='maxlength="300"'),"Salvar correção",csrf)+'</details></td>'
                rows += '<tr>'+''.join('<td>'+e(v[k])+'</td>' for k in ("stamp","modelname","kind","qty","actor","note"))+edit+'</tr>'
            filters=''.join(f'<a href="/?{urlencode({"tipo":k})}#historico">{k or "Todas"}</a>' for k in ("",*KINDS))
            nav=''.join(f'<a href="/?{e(urlencode({"tipo":kind_filter,"pagina":n}))}#historico">{label}</a>' for label,n in (("Anterior",page_number-1),("Próxima",page_number+1)) if 1<=n<=pages)
            body += '<section id="historico"><h2>Histórico de movimentações</h2><nav>'+filters+'</nav>'+(table(["Data","Modelo","Operação","Qtd.","Responsável","Observação"]+(["Correção"] if admin else []),rows) if rows else '<p>Nenhuma movimentação encontrada.</p>')+f'<footer>Página {page_number} de {pages} {nav}</footer></section>'
            self.page("Painel de estoque",body)

    def do_POST(self):
        host=self.expected_host()
        if self.headers.get("Host")!=host or self.headers.get("Origin")!="http://"+host:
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
                    if host!=ORIGIN[7:] or db.execute("SELECT 1 FROM users").fetchone():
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
                elif action=="vpn":
                    if host!=ORIGIN[7:]:
                        return self.send(403)
                    if get("enabled")=="1":
                        VPN_FLAG.touch()
                    else:
                        VPN_FLAG.unlink(missing_ok=True)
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
            self.send(303,Location="/?ok="+action)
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
html{color-scheme:dark;scroll-behavior:smooth}
body{background:radial-gradient(ellipse at 80% 0,#27231b 0,transparent 38rem),#101111}
main{max-width:1240px}.metrics article{border-top:3px solid #bd9756;background:linear-gradient(120deg,#25231f,#191a19)}
strong{font-size:42px;font-variant-numeric:tabular-nums}header b{letter-spacing:-1px}
section{box-shadow:0 5px 20px #0002}th{font-weight:600;background:#222320}tbody tr:hover{background:#24231f}
.low,.notice{background:#352d1c;color:#f2cf85;border-radius:6px;padding:4px 9px}.notice{padding:12px 16px}
nav,footer{display:flex;gap:14px;align-items:center;flex-wrap:wrap;margin:14px 0}
footer{color:#bcb7ae}.scroll{margin-top:12px}summary{padding:5px}button:hover{background:#ffdc92}
a:focus-visible,button:focus-visible,summary:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid #edc572;outline-offset:3px}
@media(max-width:600px){main{padding:18px 12px 60px}.metrics{display:grid;grid-template-columns:1fr 1fr;gap:8px}.metrics article{min-width:0;padding:12px}button,input,select{min-height:44px}strong{font-size:34px}.scroll{max-width:100%}}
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
    threading.Thread(target=vpn_listener,daemon=True).start()
    if "--abrir" in sys.argv or getattr(sys, "frozen", False):
        webbrowser.open(ORIGIN)
    server.serve_forever()
