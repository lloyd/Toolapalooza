import json
from collections import Counter, defaultdict
from datetime import datetime
from functools import cache
from itertools import combinations, product

from .rng import Rng
from .tasks import INTEGER, STRING, TITLES, US, Task, _article, _at, _iso, _midnight, _obj, _solve
from .world import DAY, NOW

BANDS = ("basic", "intermediate", "advanced", "hard", "extreme")
PER_BAND = 43
ORDERED = {"type": "array", "items": STRING}


def _names(w):
    return {i: r["name"] for i, r in w.table("person").items()}


def _quoted(names):
    return ", ".join(f'"{name}"' for name in names)


def _timestamp(text):
    return int(datetime.fromisoformat(text).timestamp())


def _spread(edges, source, start, wait, blocked=()):
    reached = {source: start}
    for when, sender, recipient in edges:
        if sender in blocked or sender not in reached or recipient in reached:
            continue
        if when >= reached[sender] + wait:
            reached[recipient] = when
    return reached


def propagation(w, rng, level):
    names = _names(w)
    source = rng.pick(sorted(names.values()))
    start = NOW - rng.between(22, 30) * DAY + rng.below(24) * 3600
    hours = rng.between(1, 8)
    prompt = (f'For a communications drill, suppose {source} alone knew the news at {_iso(start)}. '
              'A message passes it from sender to recipient at send time, regardless of subject. ')
    schema = _obj(recipients=TITLES)
    if level == 0:
        prompt += "Which other staff would get it directly from the source at or after that time? Give full names."
    else:
        if level >= 2:
            prompt += ("Also treat every pull request, whatever its current state, as a message from author "
                       "to reviewer at opening time. ")
        prompt += (f"Anyone, including the source, can pass it on repeatedly starting {hours} hours after "
                   "first learning it. ")
        if level < 3:
            prompt += ("Who eventually learns it besides the source? Give full names and when the last of them "
                       "first learned it, in the same UTC format.")
            schema = _obj(recipients=TITLES, last=STRING)
        else:
            count = level - 2
            prompt += (f"Which {count} staff other than the source should stop forwarding to leave the most "
                       "otherwise informed staff unreached? They can still receive. Break ties by the greatest "
                       "sum of first-arrival delays in minutes among those still reached, then the alphabetically "
                       "first sorted list of full names. Give those blockers, the newly unreached names and the "
                       "delay sum.")
            schema = _obj(blockers=TITLES, lost=TITLES, delay_minutes=INTEGER)

    def solve(edges, staff):
        edges.sort()
        if level == 0:
            return {"recipients": sorted({b for t, a, b in edges if a == source and t >= start})}
        base = _spread(edges, source, start, hours * 3600)
        recipients = sorted(set(base) - {source})
        if level < 3:
            return {"recipients": recipients, "last": _iso(max(base.values()))}
        best = None
        # An uninformed sender cannot affect propagation. Include them for alphabetical ties.
        for blocked in combinations(sorted(set(staff.values()) - {source}), level - 2):
            after = _spread(edges, source, start, hours * 3600, blocked)
            lost = base.keys() - after.keys()
            delay = sum(t - base[p] for p, t in after.items()) // 60
            key = (-len(lost), -delay, blocked)
            if best is None or key < best:
                best = key
                result = {"blockers": list(blocked), "lost": sorted(lost), "delay_minutes": delay}
        return result

    edges = [(m["sent"], names[m["sender"]], names[m["recipient"]]) for m in w.table("message").values()]
    if level >= 2:
        edges.extend((p["created"], names[p["author"]], names[p["reviewer"]])
                     for p in w.table("pull_request").values())
    if level >= 3 and len(_spread(sorted(edges), source, start, hours * 3600)) < 25:
        return
    truth = solve(edges, names)
    if not truth["recipients" if level < 3 else "lost"]:
        return

    def program(c):
        staff = {p["id"]: p["name"] for p in c.pages("workspace", "listPeople")}
        where = {"from": next(i for i, name in staff.items() if name == source)} if level == 0 else {}
        contacts = [(m["sentAt"], staff[m["from"]], staff[m["to"]])
                    for m in c.pages("workspace", "listMessages", **where)]
        if level >= 2:
            contacts.extend((_timestamp(p["opened_at"]), staff[p["author"]], staff[p["reviewer"]])
                            for p in c.pages("code", "list_pull_requests"))
        return solve(contacts, staff)

    return prompt, schema, truth, program, []


def _schedule(sessions, rooms, busy, leave, start, buffer):
    plan = []
    for title, attendees, minutes in sessions:
        for slot in range(start, start + 60 * DAY, 1800):
            end = slot + minutes * 60
            day = _midnight(slot)
            if slot < day + 9 * 3600 or end > day + 17 * 3600:
                continue
            if any(lo <= day <= hi and person in attendees for person, lo, hi in leave):
                continue
            taken = set()
            for lo, hi, room, guests in busy:
                if slot < hi + buffer and end + buffer > lo:
                    if guests & attendees:
                        break
                    taken.add(room)
            else:
                options = [(size, name) for name, size in rooms if size >= len(attendees) and name not in taken]
                if options:
                    room = min(options)[1]
                    plan.append({"title": title, "start": _iso(slot), "room": room})
                    busy.append((slot, end, room, attendees))
                    break
        else:
            raise LookupError("no suitable slot")
    return plan


def scheduling(w, rng, level):
    events = w.table("event")
    count = (1, 2, 4, 7, 14)[level]
    # A small room pool makes even otherwise unrelated meetings compete.
    rooms = [(r["name"], r["seats"]) for r in w.table("room").values()]
    capacity = max(size for _, size in rooms)
    eligible = [i for i, e in events.items() if e["start"] > NOW and len(e["attendees"]) <= capacity]
    selected = rng.sample(eligible, count)
    if len(selected) != count:
        return
    titles = [events[i]["title"] for i in selected]
    largest = max(len(events[i]["attendees"]) for i in selected)
    large = [r for r in rooms if r[1] >= largest]
    first = rng.pick(large)
    rooms = [first] + rng.sample([r for r in rooms if r != first], 1 + level % 3)
    start = _midnight(NOW) + rng.between(1, 8) * DAY + rng.between(18, 28) * 1800
    gap = rng.pick([15, 30, 45]) if level >= 2 else 0
    move = level >= 3
    room_names = [name for name, _ in rooms]
    prompt = (f'Plan new slots for {_quoted(titles)}, using only {_quoted(room_names)}. '
              "Process the meetings in the listed order. "
              f"Free all their old slots first. For each meeting start the search at {_iso(start)}. Use the "
              "earliest fitting hour or half-hour start, 09:00 to 17:00 UTC including the full duration, any day. "
              "Keep the attendees and duration. Avoid overlaps for the room and every attendee, counting earlier "
              "placements too. Pick the smallest fitting room at that time, then first by name. ")
    if gap:
        prompt += f"Leave at least {gap} minutes between bookings sharing a room or attendee. "
    if level >= 3:
        prompt += "Skip days when any attendee has approved leave, including both endpoints. "
    if level == 4:
        prompt += ("Try every cyclic rotation of the processing order from the same starting calendar. "
                   "Choose the plan that finishes all meetings earliest, then the smallest sum of start times, "
                   "then the fewest left rotations. ")
    prompt += ("Apply the plan, changing just starts and rooms. " if move else "Leave the calendar as is. ")
    prompt += "Return title, start in the same UTC format and room in the original listed order."
    schema = {"type": "array", "items": _obj(title=STRING, start=STRING, room=STRING)}
    sessions = [(events[i]["title"], set(events[i]["attendees"]), events[i]["minutes"]) for i in selected]
    busy = [(e["start"], e["start"] + e["minutes"] * 60, e["room"], set(e["attendees"]))
            for i, e in events.items() if i not in selected]
    leave = [(r["person"], r["start"], r["end"]) for _, r in w.find("leave", status="approved")] if move else []

    def solve(requests, choices, occupied, away):
        if level < 4:
            return _schedule(requests, choices, occupied, away, start, gap * 60)
        best = None
        for shift in range(len(requests)):
            order = requests[shift:] + requests[:shift]
            plan = _schedule(order, choices, occupied.copy(), away, start, gap * 60)
            starts = [_timestamp(row["start"]) for row in plan]
            finish = max(t + session[2] * 60 for t, session in zip(starts, order))
            key = (finish, sum(starts), shift)
            if best is None or key < best:
                best = key
                winner = plan[-shift:] + plan[:-shift]
        return winner

    try:
        truth = solve(sessions, rooms, busy, leave)
    except LookupError:
        return
    edits = []
    if move:
        for i, row in zip(selected, truth):
            for field, value in (("start", _timestamp(row["start"])), ("room", row["room"])):
                if events[i][field] != value:
                    edits.append(["update", "event", i, field, value])
        if not edits:
            return

    def program(c):
        calendar = {e["title"]: e for e in c.pages("workspace", "listEvents")}
        choices = [(r["name"], r["seats"]) for r in c.pages("workspace", "listRooms")
                   if r["name"] in room_names]
        requests = [(t, set(calendar[t]["attendeeIds"]), calendar[t]["durationMinutes"]) for t in titles]
        occupied = [(e["startsAt"], e["startsAt"] + e["durationMinutes"] * 60, e["room"], set(e["attendeeIds"]))
                    for t, e in calendar.items() if t not in titles]
        away = []
        if move:
            ids = {p["name"]: p["id"] for p in c.pages("workspace", "listPeople")}
            staff = {p["id"]: ids[p["full_name"]] for p in c.pages("people", "employees-list")}
            away = [(staff[r["employee"]], _at(r["first_day"], US), _at(r["last_day"], US))
                    for r in c.pages("people", "time-off-list", status="approved")]
        plan = solve(requests, choices, occupied, away)
        if move:
            for row in plan:
                event = calendar[row["title"]]
                slot = _timestamp(row["start"])
                if (slot, row["room"]) != (event["startsAt"], event["room"]):
                    c("workspace", "updateEvent", eventId=event["id"], startsAt=slot, room=row["room"])
        return plan

    return prompt, schema, truth, program, edits


def _pack(groups, cap):
    # Split the cartesian product so a ten-project brief needs two five-project searches.
    def options(half):
        counts, first = Counter(), {}
        for bundle in product(*half):
            total = sum(words for _, words in bundle)
            if total <= cap:
                counts[total] += 1
                if total not in first:
                    first[total] = [title for title, _ in bundle]
        return counts, first

    mid = len(groups) // 2
    left, prefix = options(groups[:mid])
    right, suffix = options(groups[mid:])
    remaining = sorted(right)
    best, ways = -1, 0
    for a in sorted(left):
        while remaining and a + remaining[-1] > cap:
            remaining.pop()
        if not remaining:
            break
        b = remaining[-1]
        if a + b > best:
            best, ways, titles = a + b, 0, prefix[a] + suffix[b]
        if a + b == best:
            ways += left[a] * right[b]
            titles = min(titles, prefix[a] + suffix[b])
    if best < 0:
        raise LookupError("no brief fits")
    return {"titles": titles, "words": best, "optimal_count": ways}


def packing(w, rng, level):
    projects = rng.sample(sorted(p["name"] for p in w.table("project").values()), (2, 3, 5, 7, 10)[level])

    def groups(rows):
        return [sorted((title, words) for title, words in rows if title.startswith(project + " "))
                for project in projects]

    docs = groups([(d["title"], d["words"]) for d in w.table("document").values()])
    if not all(docs):
        return
    minimum = sum(min(size for _, size in g) for g in docs)
    maximum = sum(max(size for _, size in g) for g in docs)
    cap = rng.between(minimum + (maximum - minimum) // 3, minimum + 2 * (maximum - minimum) // 3)
    prompt = (f"Build a reading packet of at most {cap} words. Choose exactly one document with each of these "
              f"title prefixes in order, {_quoted(projects)}. Require a space after each prefix. Maximize total words. "
              "Give the chosen titles in prefix order, the word total and the number of distinct selections "
              "at that total. For ties return the lexicographically first title sequence, case sensitive.")
    schema = _obj(titles=ORDERED, words=INTEGER, optimal_count=INTEGER)
    truth = _pack(docs, cap)

    def program(c):
        if level < 2:
            rows = [(d["title"], d["wordCount"]) for p in projects
                    for d in c.pages("workspace", "searchDocuments", query=p + " ")
                    if d["title"].startswith(p + " ")]
        else:
            rows = [(d["title"], d["wordCount"]) for d in c.pages("workspace", "listDocuments")]
        return _pack(groups(rows), cap)

    return prompt, schema, truth, program, []


def _ledger(flows, opening, rate):
    balance = opening
    low = fees = 0
    worst = ""
    for day in range(min(flows), max(flows) + DAY, DAY):
        balance += flows.get(day, 0)
        fee = (max(0, -balance) * rate + 9999) // 10000
        fees += fee
        balance -= fee
        if not worst or balance < low:
            low, worst = balance, _iso(day)[:10]
    return {"closing": balance, "minimum": low, "first_low": worst, "fees": fees}


def reconciliation(w, rng, level):
    projects = sorted(rng.sample(list(w.table("project")), (1, 2, 4, 7, 10)[level]))
    names = [w.get("project", i)["name"] for i in projects]
    cutoff = _midnight(NOW) - rng.between(20, 45) * DAY
    rate = rng.between(5, 45) if level >= 2 else 0
    opening = rng.between(100, 5000) * 100
    statuses = ["approved", "reimbursed"]
    if level >= 1:
        statuses.append("submitted")
    prompt = (f"Reconstruct one pooled cash account for {_quoted(names)} with {opening} cents at opening. "
              f"Debit {', '.join(statuses)} expenses on submission. Include only invoices due on or after "
              f"{_iso(cutoff)[:10]}. Credit paid invoices on their due date. ")
    if level >= 3:
        discount = rng.between(3, 20)
        prompt += (f"Also credit sent and overdue invoices {discount} days after their due date at 85% of face "
                   "value, rounding each credit down to whole cents. ")
    prompt += ("Ignore other records. Net each calendar day, from the first included transaction through the "
               "last inclusive. ")
    if rate:
        prompt += (f"At every day end, even on idle days, charge {rate} basis points of any negative balance's "
                   "magnitude, rounded up to a cent, against the account. ")
    else:
        prompt += "There are no fees. "
    prompt += ("Give closing balance, lowest day-end balance, first date at that low (YYYY-MM-DD) and total "
               "fees, all amounts in cents after fees. ")
    fields = dict(closing=INTEGER, minimum=INTEGER, first_low=STRING, fees=INTEGER)
    if level == 4:
        prompt += ("Then find the smallest extra opening deposit in cents that cuts total fees by at least "
                   "half. Give that deposit and the exact fees with it.")
        fields.update(deposit=INTEGER, reduced_fees=INTEGER)

    def solve(expenses, invoices):
        flows = defaultdict(int)
        for status, day, amount in expenses:
            if status in statuses:
                flows[day] -= amount
        for status, due, amount in invoices:
            if due < cutoff:
                continue
            if status == "paid":
                flows[due] += amount
            elif level >= 3 and status in ("sent", "overdue"):
                flows[due + discount * DAY] += amount * 85 // 100
        if not flows:
            raise LookupError("empty ledger")
        result = _ledger(flows, opening, rate)
        if level == 4:
            lo, hi = 0, max(0, -result["minimum"])
            while lo < hi:
                mid = (lo + hi) // 2
                if _ledger(flows, opening + mid, rate)["fees"] * 2 <= result["fees"]:
                    hi = mid
                else:
                    lo = mid + 1
            result.update(deposit=lo, reduced_fees=_ledger(flows, opening + lo, rate)["fees"])
        return result

    expenses = [(e["status"], e["submitted"], e["amount"]) for e in w.table("expense").values()
                if e["project"] in projects]
    invoices = [(i["status"], i["due"], i["amount"]) for i in w.table("invoice").values()
                if i["project"] in projects]
    if not any(s in statuses for s, _, _ in expenses):
        return
    if not any(s == "paid" and due >= cutoff for s, due, _ in invoices):
        return
    truth = solve(expenses, invoices)
    if level >= 2 and not truth["fees"]:
        return

    def program(c):
        codes = [r["id"] for r in c.pages("billing", "billing-codes-list") if r["name"] in names]

        def rows(tool):
            if level < 3:
                for code in codes:
                    yield from c.pages("billing", tool, billing_code=code)
            else:
                for row in c.pages("billing", tool):
                    if row["billing_code"] in codes:
                        yield row

        debits = [(r["status"], _at(r["submitted_on"], US), round(r["amount"] * 100))
                  for r in rows("expenses-list")]
        credits = [(r["status"], _at(r["due_date"], US), round(r["amount_due"] * 100))
                   for r in rows("invoices-list")]
        return solve(debits, credits)

    return prompt, _obj(**fields), truth, program, []


def _matching(costs, candidates):
    # Keeping two completions per subset suffices for the runner-up, even on a tie.
    @cache
    def best(mask):
        index = mask.bit_count()
        if index == len(costs):
            return [(0, ())]
        options = []
        for j, name in enumerate(candidates):
            if mask & (1 << j) or name not in costs[index]:
                continue
            for total, rest in best(mask | (1 << j)):
                options.append((costs[index][name] + total, (name,) + rest))
        return sorted(options)[:2]

    result = best(0)
    best.cache_clear()
    return result


def matching(w, rng, level):
    names = _names(w)
    prs = w.table("pull_request")
    count = (2, 3, 5, 8, 12)[level]
    selected = rng.sample([i for i, p in prs.items() if p["status"] == "open"], count)
    if len(selected) != count:
        return
    titles = [prs[i]["title"] for i in selected]
    candidates = sorted(rng.sample(sorted(names.values()), count))
    penalty = rng.between(50, 300) if level >= 2 else 0
    prompt = (f"Pair these open pull requests in order, {_quoted(titles)}, with one reviewer each from "
              f"{', '.join(candidates)}. Use each once. Exclude the author and current reviewer of each request. "
              "A pair costs the square of the sum of its lines added and the reviewer's total lines added on "
              "all other open reviews outside this batch. ")
    if penalty:
        prompt += (f"Before squaring, add {penalty} lines if the reviewer has never reviewed a merged request "
                   "on that repository. ")
    prompt += ("Minimize total cost across the batch. Break ties by the alphabetically first sequence of "
               "reviewer full names in request order. Give that sequence and the total cost. ")
    schema = _obj(reviewers=ORDERED, cost=INTEGER)
    if level == 4:
        prompt += ("Also give the runner-up sequence and its cost, ranking all distinct valid sequences by "
                   "the same rules. ")
        schema = _obj(reviewers=ORDERED, cost=INTEGER, second=ORDERED, second_cost=INTEGER)
    prompt += "Apply the winning assignments only." if level >= 3 else "Just propose the assignments."

    def solve(rows):
        load = Counter()
        known = set()
        for title, (author, reviewer, repo, state, lines) in rows.items():
            if state == "open" and title not in titles:
                load[reviewer] += lines
            if state == "merged":
                known.add((reviewer, repo))
        costs = []
        for title in titles:
            author, reviewer, repo, _, lines = rows[title]
            costs.append({name: (load[name] + lines + (0 if (name, repo) in known else penalty)) ** 2
                          for name in candidates if name not in (author, reviewer)})
        options = _matching(costs, candidates)
        if not options or (level == 4 and len(options) < 2):
            raise LookupError("insufficient valid assignments")
        result = {"cost": options[0][0], "reviewers": list(options[0][1])}
        if level == 4:
            result.update(second_cost=options[1][0], second=list(options[1][1]))
        return result

    try:
        truth = solve({p["title"]: (names[p["author"]], names[p["reviewer"]], p["repo"], p["status"], p["additions"])
                       for p in prs.values()})
    except LookupError:
        return
    ids = {name: i for i, name in names.items()}
    edits = []
    if level >= 3:
        edits = [["update", "pull_request", i, "reviewer", ids[name]]
                 for i, name in zip(selected, truth["reviewers"])]

    def program(c):
        staff = {p["id"]: p["name"] for p in c.pages("code", "list_members")}
        where = {} if penalty else {"state": "open"}
        records = {p["title"]: p for p in c.pages("code", "list_pull_requests", **where)}
        answer = solve({t: (staff[p["author"]], staff[p["reviewer"]], p["repository"], p["state"], p["lines_added"])
                        for t, p in records.items()})
        if level >= 3:
            by_name = {name: i for i, name in staff.items()}
            for title, reviewer in zip(titles, answer["reviewers"]):
                c("code", "request_review_pull_request", pull_request_id=records[title]["id"],
                  reviewer=by_name[reviewer])
        return answer

    return prompt, schema, truth, program, edits


def dispatch(w, rng, level):
    names = _names(w)
    crew = sorted(rng.sample(sorted(names.values()), (3, 4, 6, 9, 14)[level]))
    bounds = [(3, 5), (6, 9), (12, 18), (24, 36), (60, 75)]
    limit = rng.between(*bounds[level])
    priorities = ["urgent", "high", "medium", "low"]
    overhead = rng.between(2, 8) if level >= 2 else 0
    cooldown = (0, 0, 1, 2, 5)[level]
    prompt = (f"Redistribute the first {limit} open tickets company-wide among {', '.join(crew)}. "
              "Order by urgent, high, medium, low, then oldest creation time, then case-sensitive title. ")
    if level >= 1:
        prompt += "Use each person's total points on in-progress tickets as their initial load. "
    else:
        prompt += "Start each person's load at zero. "
    prompt += ("For each ticket exclude the reporter and original assignee. Choose the lowest current load, "
               "breaking ties by full name alphabetically. Add the ticket's points to that person's load. ")
    if overhead:
        prompt += (f"Also exclude anyone chosen in the last {cooldown} steps. After each assignment add "
                   f"{overhead} extra load for the first ticket that person gets from each project in this batch. ")
    prompt += ("Give final loads in the listed staff order, the number of distinct projects handled by each in this "
               "batch in that order and the last recipient's full name. ")
    prompt += "Apply all these reassignments only." if level >= 2 else "Run this as a simulation only."
    numbers = {"type": "array", "items": INTEGER}
    schema = _obj(loads=numbers, projects=numbers, last=STRING)

    def solve(rows, existing):
        load = Counter()
        if level >= 1:
            for name, points in existing:
                load[name] += points
        seen = defaultdict(set)
        changes = []
        recent = []
        for _, _, title, owner, reporter, project, points in sorted(rows)[:limit]:
            eligible = [p for p in crew if p not in (owner, reporter) and p not in recent]
            chosen = min(eligible, key=lambda p: (load[p], p))
            load[chosen] += points + (overhead if project not in seen[chosen] else 0)
            seen[chosen].add(project)
            changes.append((title, chosen))
            if cooldown:
                recent = (recent + [chosen])[-cooldown:]
        return {"loads": [load[p] for p in crew], "projects": [len(seen[p]) for p in crew],
                "last": changes[-1][1]}, changes

    tickets = w.find("ticket", status="open")
    if len(tickets) < limit:
        return
    rows = [(priorities.index(t["priority"]), t["created"], t["title"], names[t["assignee"]],
             names[t["reporter"]], t["project"], t["points"]) for _, t in tickets]
    truth, plan = solve(rows, [(names[t["assignee"]], t["points"]) for _, t in w.find("ticket", status="in_progress")])
    ids = {name: i for i, name in names.items()}
    ticket_ids = {t["title"]: i for i, t in tickets}
    edits = []
    if level >= 2:
        edits = [["update", "ticket", ticket_ids[title], "assignee", ids[name]] for title, name in plan]

    def program(c):
        users = {r["id"]: r["name"] for r in c.pages("tracker", "list_users")}
        opened = {r["title"]: r for r in c.pages("tracker", "list_tickets", status="open")}
        queue = [(priorities.index(r["priority"]), _timestamp(r["created_at"]), title, users[r["assignee_id"]],
                  users[r["reporter_id"]], r["project_id"], r["points"]) for title, r in opened.items()]
        initial = [(users[r["assignee_id"]], r["points"])
                   for r in c.pages("tracker", "list_tickets", status="in_progress")] if level else []
        result, assignments = solve(queue, initial)
        if level >= 2:
            by_name = {name: i for i, name in users.items()}
            for title, name in assignments:
                c("tracker", "assign_ticket", ticket_id=opened[title]["id"], assignee_id=by_name[name])
        return result

    return prompt, schema, truth, program, edits


GENERATORS = (propagation, scheduling, packing, reconciliation, matching, dispatch)


def build(seed, world, packages, mirrored):
    tasks, prompts, answers = [], set(), set()
    for level, band in enumerate(BANDS):
        for gen in GENERATORS:
            family = gen.__name__
            for n in range(1, PER_BAND + 1):
                task_id = f"{band}-{family}-{n:02d}"
                rng = Rng("reasoning", seed, task_id)
                for _ in range(200):
                    case = gen(world, rng, level)
                    if not case or case[0] in prompts:
                        continue
                    answer = json.dumps(case[2], sort_keys=True)
                    if answer not in answers:
                        answers.add(answer)
                        break
                else:
                    raise AssertionError(f"{task_id}: exhausted distinct cases")
                prompt, schema, truth, program, edits = case
                prompts.add(prompt)
                p = rng.pick(list(world.table("person").values()))
                team = world.get("team", p["team"])["name"]
                intro = f"I'm {p['name']}, {_article(p['title'])} on the {team} team."
                task = Task(task_id, family, p["name"], f"{intro} {prompt}", schema, difficulty=band)
                _solve(task, gen, world, packages, program, truth, mirrored, edits)
                tasks.append(task)
    return tasks
