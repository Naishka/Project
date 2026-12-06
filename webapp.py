"""Локальный учебный стенд. Запуск: python3 webapp.py"""
import argparse
import calendar
import html
import json
import re
import secrets
import sqlite3
import sys
import uuid
from contextlib import closing
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib import request, parse

HERE = Path(__file__).resolve().parent
RULES = json.loads((HERE / "rules.json").read_text(encoding="utf-8"))
RULE = "early-close-v1"
QUERY = """SELECT s.*, r.snapshot_id FROM subscription AS s
           LEFT JOIN settlement AS r ON r.subscription_id = s.id ORDER BY s.id"""


def connect(db):
    conn = sqlite3.connect(db, timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def initialize(db):
    with closing(connect(db)) as conn, conn:
        conn.executescript((HERE / "schema.sql").read_text(encoding="utf-8"))
        conn.executemany("INSERT OR IGNORE INTO subscription VALUES(?,?,?,?,?)", [
            ("SUB-001", "Робототехника · Р-1", "2026-10-01", "2026-12-31", 1200000),
            ("SUB-002", "Математика · М-2", "2026-11-01", "2027-01-31", 1500000),
        ])


def month_number(day):
    return day.year * 12 + day.month


def calculate(sid, start_date, end_date, close_date, purchase_kopecks):
    start, end, close = (date.fromisoformat(d) for d in (start_date, end_date, close_date))
    if start.day != 1 or end.day != calendar.monthrange(end.year, end.month)[1]:
        raise ValueError("Срок абонемента должен охватывать полные календарные месяцы.")
    if not start <= close <= end:
        raise ValueError("Дата завершения должна входить в срок действия абонемента.")
    if type(purchase_kopecks) is not int or purchase_kopecks <= 0:
        raise ValueError("Цена покупки должна быть положительным целым числом копеек.")
    total = month_number(end) - month_number(start) + 1
    remaining = month_number(end) - month_number(close)
    # Дробные копейки требуют утвержденного заказчиком порядка округления.
    refund, remainder = divmod(purchase_kopecks * remaining, 2 * total)
    if remainder:
        raise ValueError("Сумма содержит долю копейки. Требуется согласовать округление.")
    return dict(version=1, subscription_id=sid, start_date=start_date, end_date=end_date,
                close_date=close_date, purchase_kopecks=purchase_kopecks, months_total=total,
                months_remaining=remaining, refund_kopecks=refund, rule_id=RULE)


def validate_snapshot(s):
    if not isinstance(s, dict):
        raise ValueError("Ожидался объект JSON.")
    if not all(isinstance(s.get(k),str) and s[k].strip() for k in
               ("snapshot_id","subscription_id","start_date","end_date","close_date","rule_id")):
        raise ValueError("Не заполнены идентификаторы или даты снимка.")
    if any(type(s.get(k)) is not int for k in ("version","purchase_kopecks","months_total",
                                               "months_remaining","refund_kopecks")):
        raise ValueError("Версия, суммы и число месяцев должны быть целыми числами.")
    expected = calculate(*(s[k] for k in ("subscription_id","start_date","end_date","close_date","purchase_kopecks")))
    if any(s.get(k) != v for k,v in expected.items()):
        raise ValueError("Снимок расходится с правилом досрочного завершения.")
    return {**expected, "snapshot_id":s["snapshot_id"]}


def prepare(conn, sid, close_date):
    sub = conn.execute("SELECT * FROM subscription WHERE id=?", (sid,)).fetchone()
    if not sub:
        raise ValueError("Абонемент не найден.")
    return calculate(sid, sub["start_date"], sub["end_date"], close_date, sub["purchase_kopecks"])


def post(db, sid, close_date):
    with closing(connect(db)) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        s = prepare(conn, sid, close_date)
        s["snapshot_id"] = uuid.uuid4().hex
        try:
            conn.execute("INSERT INTO settlement(snapshot_id,subscription_id,payload) VALUES (?,?,?)",
                         (s["snapshot_id"], sid, json.dumps(s, ensure_ascii=False)))
        except sqlite3.IntegrityError as exc:
            raise ValueError("По этому абонементу уже есть проведенный перерасчет.") from exc
        return s


def money(kopecks):
    return f"{kopecks // 100:,}".replace(",", " ") + f",{kopecks % 100:02d} ₽"


def model_explanation(model, fragments, months_remaining):
    instruction = (
        "Объясни по-русски причину результата досрочного завершения абонемента. "
        "Используй только переданные правила и признак наличия будущих месяцев. "
        "Одним или двумя предложениями поясни, почему месяц завершения оплачивается "
        "полностью и что происходит с будущими месяцами. Если будущих месяцев нет, "
        "укажи, что возврата по этому основанию нет. Используй слова «половина» "
        "или «часть стоимости» по правилу. Не пиши суммы, числа, даты, ссылки "
        "и другие основания возврата. Верни JSON с полем explanation."
    )
    schema = {
        "type": "object",
        "properties": {"explanation": {"type": "string"}},
        "required": ["explanation"],
        "additionalProperties": False,
    }
    context = {
        "rules": list(fragments.values()),
        "has_future_months": months_remaining > 0,
    }
    payload = {
        "model": model,
        "stream": False,
        "think": False,
        "format": schema,
        "options": {"temperature": 0, "num_ctx": 2048, "num_predict": 180},
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
        ],
    }
    req = request.Request(
        "http://127.0.0.1:11434/api/chat",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with request.urlopen(req, timeout=45) as response:
        answer = json.loads(response.read(80000))
    if answer.get("done") is not True:
        raise ValueError("Ollama вернула незавершенный ответ.")
    result = json.loads(answer["message"]["content"])
    explanation = result["explanation"].strip()
    if not 30 <= len(explanation) <= 500 or re.search(r"[\d₽$€%]", explanation):
        raise ValueError("Ответ модели вышел за пределы формата пояснения.")
    return explanation, answer["model"]


def explain(s, model=None):
    s = validate_snapshot(s)
    rule = RULES[s["rule_id"]]
    result = (
        f"Возврат {money(s['refund_kopecks'])}. "
        f"Полных месяцев после месяца закрытия: {s['months_remaining']} из {s['months_total']}."
    )
    body = " ".join(rule["fragments"].values())
    explanation = {
        "mode": "Резервный режим · локальные правила",
        "text": result + " " + body,
        "source": rule["source"],
        "rule_id": s["rule_id"],
    }
    if model:
        try:
            generated, model_used = model_explanation(model, rule["fragments"], s["months_remaining"])
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return explanation
        explanation.update(
            mode=f"Локальная модель · {model_used}",
            text=result + " " + generated,
            model=model_used,
            rule_text=body,
        )
    return explanation


def e(value):
    return html.escape(str(value),quote=True)


CSS = """
*{box-sizing:border-box}body{margin:0;color:#18332b;font:17px/1.45 -apple-system,BlinkMacSystemFont,Arial,sans-serif;background:#f4f7f5}
header{background:#193a32;padding:17px 5vw;color:white;display:flex;justify-content:space-between;align-items:center}header b{font-size:22px}header span{color:#dcece4;font-size:15px}
main{max-width:1040px;margin:34px auto;padding:0 30px}h1{font-size:35px;margin:8px 0 22px;font-weight:670;letter-spacing:-1px}h2{font-size:22px;margin:0 0 12px}
section{background:white;border:1px solid #cddbd3;border-radius:8px;padding:23px 25px;margin:14px 0}a{color:#166045}a.back{font-size:15px}
table{width:100%;border-collapse:collapse;text-align:left}th,td{padding:13px 8px;border-bottom:1px solid #dae4dd}thead th{font-size:14px;color:#496154}
td:first-child,th:first-child{padding-left:0}tbody tr:last-child td{border:0}.muted{color:#4f6459}.price{font-size:30px;font-weight:650;color:#155b42;margin:6px 0 10px}
button{border:0;background:#216d50;color:#fff;border-radius:5px;padding:10px 17px;font:inherit;cursor:pointer}input{font:inherit;border:1px solid #7f998a;padding:8px;border-radius:4px;margin:5px 12px 5px 4px}
dl{display:grid;grid-template-columns:1fr 1fr;margin:5px 0}dt,dd{padding:6px 0;margin:0}dd{font-weight:600}.err{background:#fff4ef;color:#832f21}p{margin:9px 0}
"""


def page(title, content):
    return f'<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>{e(title)}</title><style>{CSS}</style><header><b>Центр детского развития</b><span>Учет абонементов · Учебный стенд</span></header><main>{content}</main></html>'


def catalogue(db):
    with closing(connect(db)) as c:
        rows = list(c.execute(QUERY))
    parts=[]
    for row in rows:
        sid=e(row["id"])
        if row["snapshot_id"]:
            link=f'/document?id={e(row["snapshot_id"])}'; action='Открыть документ';state='Перерасчет проведен'
        else:
            link=f'/calculate?id={sid}'; action='Рассчитать';state='Доступен расчет'
        parts.append(f'<tr><td>{sid}</td><td>{e(row["group_name"])}</td><td>{money(row["purchase_kopecks"])}</td><td>{state}</td><td><a href="{link}">{action}</a></td></tr>')
    return page("Абонементы", '<h1>Абонементы</h1><section><h2>Досрочное завершение</h2><table><thead><tr><th>Абонемент</th><th>Группа</th><th>Цена покупки</th><th>Состояние</th><th>Действие</th></tr></thead><tbody>'+''.join(parts)+'</tbody></table></section>')


BACK='<a class="back" href="/">← Абонементы</a>'
def detail(s, heading):
    return f'<section><h2>{heading}</h2><dl><dt>Абонемент</dt><dd>{e(s["subscription_id"])}</dd><dt>Срок действия</dt><dd>{e(s["start_date"])} / {e(s["end_date"])}</dd><dt>Дата досрочного завершения</dt><dd>{e(s["close_date"])}</dd><dt>Цена покупки</dt><dd>{money(s["purchase_kopecks"])}</dd><dt>Полных месяцев после закрытия</dt><dd>{s["months_remaining"]} из {s["months_total"]}</dd></dl><p class="price">К возврату {money(s["refund_kopecks"])}</p></section>'


def application(db, model, token, method, path, data):
    sid=data.get('id','')
    if method=="GET" and path=="/": return 200,catalogue(db)
    if method=="GET" and path=="/calculate":
        with closing(connect(db)) as c:
            row=c.execute("SELECT start_date FROM subscription WHERE id=?",(sid,)).fetchone()
            if not row: raise ValueError("Абонемент не найден.")
            close=data.get('date') or row[0][:8]+"21"
            s=prepare(c,sid,close)
        form=f'<section><form method="get"><input type="hidden" name="id" value="{e(sid)}"><label>Дата завершения <input type="date" required name="date" value="{e(close)}"></label><button>Пересчитать</button></form></section>'
        save=f'<form method="post" action="/post"><input type="hidden" name="csrf" value="{token}"><input type="hidden" name="id" value="{e(sid)}"><input type="hidden" name="date" value="{e(close)}"><button>Провести перерасчет</button></form>'
        return 200,page("Расчет",BACK+'<h1>Досрочное завершение</h1>'+form+detail(s,"Предварительный расчет")+save)
    if method=="POST" and path=="/post":
        if not secrets.compare_digest(data.get('csrf',''),token): return 403,page("Запрос отклонен",BACK+'<h1>Проверка формы не пройдена</h1>')
        s=post(db,sid,data.get('date',''))
        return 303,'/document?id='+s["snapshot_id"]
    if method=="GET" and path=="/document":
        with closing(connect(db)) as c:
            row=c.execute("SELECT payload FROM settlement WHERE snapshot_id=?",(sid,)).fetchone()
        if not row: return 404,page("Документ не найден",BACK+'<h1>Документ не найден</h1>')
        s=validate_snapshot(json.loads(row[0])); body=BACK+'<h1>Перерасчет проведен</h1>'+detail(s,"Документ перерасчета")
        if data.get('explain')=='1':
            a=explain(s,model)
            basis = f'<p class="muted">{e(a["rule_text"])}</p>' if a.get("rule_text") else ""
            body += (
                f'<section><h2>Объяснение суммы</h2><p class="muted">{e(a["mode"])}</p>'
                f'<p>{e(a["text"])}</p>{basis}'
                f'<p class="muted">{e(a["source"])} · {e(a["rule_id"])}</p></section>'
            )
        else:body+=f'<a href="/document?id={e(sid)}&amp;explain=1">Объяснить сумму</a>'
        return 200,page("Проведенный перерасчет",body)
    return 404,page("Страница не найдена",BACK+'<h1>Страница не найдена</h1>')


def serve(db, model, port):
    token=secrets.token_hex(32)
    class Handler(BaseHTTPRequestHandler):
        def reply(self):
            parsed=parse.urlsplit(self.path)
            try:
                if self.command=='POST':
                    length=int(self.headers.get('Content-Length','0'))
                    if not 0<=length<=8192: raise ValueError("Недопустимый размер формы.")
                    query=self.rfile.read(length).decode()
                else:query=parsed.query
                data={k:v[-1] for k,v in parse.parse_qs(query).items()}
                code,body=application(db,model,token,self.command,parsed.path,data)
            except (ValueError, KeyError) as exc:
                code,body=400,page("Операция отклонена",BACK+f'<h1>Операция отклонена</h1><section class="err">{e(exc)}</section>')
            self.send_response(code)
            if code==303:self.send_header("Location",body);body=""
            encoded=body.encode()
            self.send_header("Content-Type","text/html; charset=utf-8");self.send_header("Content-Length",str(len(encoded)));self.end_headers();self.wfile.write(encoded)
        do_GET=reply
        do_POST=reply
    with ThreadingHTTPServer(("127.0.0.1",port),Handler) as server:
        print(f"http://127.0.0.1:{server.server_port}",flush=True)
        server.serve_forever()


if __name__=="__main__":
    ap=argparse.ArgumentParser();ap.add_argument("--db",default="lab3.sqlite3");ap.add_argument("--port",type=int,default=8765)
    ap.add_argument("--model",help="Имя установленной модели Ollama");ap.add_argument("--explain-json",type=Path)
    args=ap.parse_args()
    if args.explain_json:
        try:
            result=explain(json.loads(args.explain_json.read_text(encoding="utf-8-sig")),args.model)
        except (ValueError, OSError) as exc:
            sys.exit(str(exc))
        print(json.dumps(result,ensure_ascii=False,indent=2))
    else:
        initialize(args.db);serve(args.db,args.model,args.port)
