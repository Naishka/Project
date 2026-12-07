"""Integration check for a fresh synthetic 1C cabinet demo."""
import argparse
import http.cookiejar
import json
import time
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, ProxyHandler, Request, build_opener


class Client:
    def __init__(self, base, role):
        self.base = base
        self.opener = build_opener(ProxyHandler({}), HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.profile = self.request("/api/login", {"role": role})[1]

    def request(self, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", "Origin": self.base}
        try:
            with self.opener.open(Request(self.base + path, data=data, headers=headers), timeout=5) as response:
                return response.status, json.load(response)
        except HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def perform(self, action, args=None, fail=False):
        status, response = self.request("/api/jobs", dict(action=action, args=args or {}))
        assert status == 200, (action, status, response)
        deadline = time.monotonic() + 145
        while response["state"] != "done" and time.monotonic() < deadline:
            time.sleep(.25)
            _, response = self.request("/api/jobs/" + response["id"])
        assert response["state"] == "done", action
        result = response["outcome"]
        assert result["ok"] != fail, (action, result)
        return result["error"] if fail else result["data"]


def observe(report, name, condition, **detail):
    report.append(dict(check=name, passed=bool(condition), **detail))
    assert condition, (name, detail)


def verify(base, report):
    teacher = Client(base, "teacher")
    admin = Client(base, "admin")
    assert admin.profile.get("connected"), admin.profile
    day = admin.profile["lesson_day"]
    everyone = admin.perform("schedule", {"day": day})["lessons"]
    own = teacher.perform("schedule", {"day": day})["lessons"]
    observe(report, "Расписание из 1С и фильтр роли", len(everyone) > len(own) > 0
            and all(row["teacher"] == teacher.profile["teacher"] for row in own))
    observe(report, "В расписании видны подмена и отмена",
            any(row["substitute"] for row in everyone) and any(row["cancelled"] for row in everyone))
    status, _ = teacher.request("/api/jobs", {"action": "students"})
    observe(report, "Преподаватель не получает финансовую карточку", status == 403)
    lesson = next(x for x in own if x["group"] == "Робототехника / Р-1" and x["available"] and not x["posted"])
    coords = {k: lesson[k] for k in ("schedule", "lesson")}
    journal = teacher.perform("journal", coords)
    reason = next(x["id"] for x in journal["reasons"] if x["name"] == "Справка от врача")
    pupil = next(x for x in journal["rows"] if x["name"] == "Алина Соколова")
    rows = [dict(id=row["id"], status="present", confirmed=False, reason="", purchase="") for row in journal["rows"]]
    selected = next(x for x in rows if x["id"] == pupil["id"])
    selected.update(status="absent", reason=reason, confirmed=True)
    save = dict(**coords, revision=journal["revision"], rows=rows)
    posted = teacher.perform("save_journal", save)
    observed = next(x for x in posted["rows"] if x["id"] == pupil["id"])
    observe(report, "Журнал проведён через 1С", posted["posted"] and bool(posted["number"]), document=posted["number"])
    observe(report, "Подтверждение нельзя прислать от преподавателя", not observed["confirmed"])
    repeated = teacher.perform("save_journal", save)
    observe(report, "Повтор не создаёт второй журнал", repeated["document"] == posted["document"])
    selected["reason"] = ""
    conflict = teacher.perform("save_journal", save, fail=True)
    observe(report, "Устаревший запрос не затирает журнал", "изменился" in conflict)
    fresh = admin.perform("journal", coords)
    updates = [{key: row[key] for key in ["id","status","reason","confirmed","purchase"]} for row in fresh["rows"]]
    next(x for x in updates if x["id"] == pupil["id"])["confirmed"] = True
    pass_owner = next(x for x in fresh["rows"] if x["name"] == "Михаил Орлов")
    paid = next(x for x in pass_owner["passes"] if x["remaining"] == 4)
    next(x for x in updates if x["id"] == pass_owner["id"])["purchase"] = paid["id"]
    admin.perform("save_journal", dict(**coords, revision=fresh["revision"], rows=updates))
    student = admin.perform("student", {"id": pupil["id"]})
    observe(report, "Карточка видит подтверждённый уважительный пропуск",
            any(row["eligible"] and row["lesson"] == lesson["lesson"] for row in student["absences"]))
    passes = admin.perform("student", {"id": pass_owner["id"]})["passes"]
    observe(report, "Разовая оплата списана в 1С", next(x for x in passes if x["id"] == paid["id"])["remaining"] == 3)
    args = dict(type="subscription", purchase=student["subscriptions"][0]["id"], close_date=day)
    draft = admin.perform("draft_refund", args)
    observe(report, "1С рассчитывает черновик с двумя основаниями", not draft["posted"] and draft["amount"] == 6000
            and len(draft["lines"]) == 2, document=draft["number"], amount=draft["amount"])
    repeated = admin.perform("draft_refund", args)
    observe(report, "Повтор использует тот же черновик", repeated["id"] == draft["id"])
    refunds = admin.perform("refunds")
    sample = next(x for x in refunds if x["number"] == "ДЕМО-QWEN")
    explanation = admin.perform("explain", {"id": sample["id"]})
    observe(report, "Пояснение живой Qwen из проведённого документа",
            explanation["mode"] == "Локальная модель · qwen3:8b" and "083,63" in explanation["text"],
            mode=explanation["mode"], amount=sample["amount"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True)
    args = parser.parse_args()
    outcomes = []
    try:
        verify(args.url.rstrip("/"), outcomes)
    finally:
        print(json.dumps(outcomes, ensure_ascii=False, indent=2))
