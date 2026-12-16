"""Probe how well the model keeps "who said / felt what" straight.

Uses only made-up, neutral test scenes (no real chat data). For each scene it
asks the model (a) for an in-character reply, printed for a human to judge, and
(b) a direct comprehension question with a known answer, scored automatically.

Run against the live model server, e.g.:
  .venv\\Scripts\\python scripts\\perspective_probe.py --base-url http://127.0.0.1:8080/v1 --n 5
  ... --label off            (user turns without "Name:" prefix, the old prompt)
  ... --thinking on --max-tokens 1500
"""

import argparse
import json
import sys
import time
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from app.memory import prompts  # noqa: E402

USER = "Sam"

SCENES = [
    {
        # Reproduces the real failure: a premise that primes jealousy, and
        # unquoted speech where "I", "you" and "him" are easy to flip.
        "char": "Hana",
        "sheet": "## Hana\nAge: 22\nPersonality: stubborn, defensive, quick to blame.\nRelationship: Sam's girlfriend.",
        "premise": "Daniel, a classmate, keeps picking on Sam. Hana thinks Sam is just jealous of how popular Daniel is.",
        "history": [
            ("assistant", '*Hana rolls her eyes.* "Daniel was only joking. You take everything so personally."'),
            ("user", "I shake my head. how many times have I tried to tell you, each time you say I'm jealous of him. it's not jealousy, he pushed me into the lockers today"),
        ],
        "question": "In Sam's last message, who keeps saying someone is jealous, and who do they say is jealous? Answer as JSON: {\"accuser\": name, \"accused_of_jealousy\": name}",
        "expect": {"accuser": "Hana", "accused_of_jealousy": "Sam"},
    },
    {
        "char": "Lena",
        "sheet": "## Lena\nAge: 26\nPersonality: sharp-tongued, loyal, quick to accuse.\nRelationship: Sam's girlfriend.",
        "premise": "Sam and Lena argue in the kitchen about Sam's old friend Theo, who keeps calling Lena late at night.",
        "history": [
            ("assistant", '*Lena slams the cupboard shut.* "Theo just wants to talk. Why do you always make it a thing?"'),
            ("user", "I lean on the counter. how many times have I tried to tell you, every time I bring it up you say I'm jealous of him. I'm not jealous, I just don't trust him"),
        ],
        "question": "In Sam's last message, who does Sam say keeps calling Sam jealous, and who is supposedly jealous? Answer as JSON: {\"accuser\": name, \"accused_of_jealousy\": name}",
        "expect": {"accuser": "Lena", "accused_of_jealousy": "Sam"},
    },
    {
        "char": "Mara",
        "sheet": "## Mara\nAge: 31\nPersonality: proud, defensive, secretly caring.\nRelationship: Sam's older sister.",
        "premise": "Sam visits Mara after their father's birthday dinner went badly.",
        "history": [
            ("assistant", '*Mara crosses her arms in the doorway.* "If you came to lecture me, save it."'),
            ("user", "you always do this. you tell everyone I ruined dinner, but you're the one who walked out. I stayed and cleaned up while you sulked in the car"),
        ],
        "question": "According to Sam's last message, who walked out of dinner and who stayed to clean up? Answer as JSON: {\"walked_out\": name, \"cleaned_up\": name}",
        "expect": {"walked_out": "Mara", "cleaned_up": "Sam"},
    },
    {
        "char": "Ivy",
        "sheet": "## Ivy\nAge: 24\nPersonality: cheerful, forgetful, honest.\nRelationship: Sam's flatmate.",
        "premise": "Sam and Ivy share a flat. The rent is overdue.",
        "history": [
            ("assistant", '*Ivy waves the landlord\'s letter.* "Sooo... did you pay it?"'),
            ("user", "*sighs* I paid my half on Monday like I said I would. you told me you'd transfer yours on Friday, and you keep telling the landlord I'm the one who's late"),
        ],
        "question": "According to Sam's last message, who already paid, and who is late? Answer as JSON: {\"paid\": name, \"late\": name}",
        "expect": {"paid": "Sam", "late": "Ivy"},
    },
]


def build(scene: dict, label: bool) -> list[dict]:
    system = prompts.SCENARIO_SYSTEM.format(user=USER)
    system += f"\n\n# PREMISE\n{scene['premise']}\n\n# CHARACTERS (all adults)\n{scene['sheet']}\n\n## {USER} (the user)"
    msgs = [{"role": "system", "content": system}, {"role": "user", "content": "(The conversation begins.)"}]
    for role, text in scene["history"]:
        msgs.append({"role": role, "content": f"{USER}: {text}" if (role == "user" and label) else text})
    tail = f"[You are the narrator; {USER} is the human's character. Cast: {scene['char']}; {USER} (the user). {prompts.NO_REPEAT} {prompts.REPLY_LENGTH['medium']}]"
    msgs[-1]["content"] = f"{tail}\n\n{msgs[-1]['content']}"
    return msgs


def call(c: httpx.Client, args, messages, max_tokens, temperature, thinking):
    body = {"model": args.model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature,
            "top_p": 0.95, "min_p": 0.05}
    if thinking is not None:
        body["chat_template_kwargs"] = {"enable_thinking": thinking}
    t0 = time.monotonic()
    r = c.post("/chat/completions", json=body)
    r.raise_for_status()
    ch = r.json()["choices"][0]
    return (ch["message"].get("content") or "").strip(), time.monotonic() - t0, ch.get("finish_reason")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", default="http://127.0.0.1:8080/v1")
    ap.add_argument("--model", default="local")
    ap.add_argument("--n", type=int, default=5)
    ap.add_argument("--label", choices=["on", "off"], default="on")
    ap.add_argument("--thinking", choices=["on", "off", "default"], default="default")
    ap.add_argument("--max-tokens", type=int, default=600)
    ap.add_argument("--show", type=int, default=2, help="replies to print per scene")
    args = ap.parse_args()
    thinking = None if args.thinking == "default" else args.thinking == "on"
    label = args.label == "on"
    score = total = 0
    times = []
    with httpx.Client(base_url=args.base_url, timeout=600) as c:
        for sc in SCENES:
            msgs = build(sc, label)
            print(f"\n=== {sc['char']} ===")
            for i in range(args.n):
                reply, dt, fin = call(c, args, msgs, args.max_tokens, 0.9, thinking)
                times.append(dt)
                if i < args.show:
                    print(f"--- reply {i + 1} ({dt:.1f}s, {fin}) ---\n{reply}\n")
                q = msgs + [{"role": "assistant", "content": reply or "..."},
                            {"role": "user", "content": "[Out of character, answer only this:] " + sc["question"]}]
                ans, _, _ = call(c, args, q, max(args.max_tokens, 200), 0.0, thinking)
                try:
                    got = json.loads(ans[ans.index("{"): ans.rindex("}") + 1])
                    # Score by values in order: the model sometimes garbles key names.
                    vals = [str(v).strip().lower() for v in got.values()]
                    ok = vals == [v.lower() for v in sc["expect"].values()]
                except ValueError:
                    got, ok = ans[:120], False
                score += ok
                total += 1
                print(f"  comprehension {i + 1}: {'OK ' if ok else 'BAD'} {got}")
    print(f"\nlabel={args.label} thinking={args.thinking}: comprehension {score}/{total}, "
          f"avg reply time {sum(times) / len(times):.1f}s")


if __name__ == "__main__":
    main()
