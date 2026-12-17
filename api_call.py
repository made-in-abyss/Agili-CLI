import os
from dotenv import load_dotenv
import requests
import json
import interface
import sys
from tool import TOOL_SCHEMAS, TOOL_REGISTRY,get_schemas, dispatch
from skill import SKILL_SCHEMAS, SKILL_REGISTRY, skill_index
ALL_SCHEMAS = TOOL_SCHEMAS + SKILL_SCHEMAS
ALL_REGISTRY = {**TOOL_REGISTRY, **SKILL_REGISTRY}
from settings import get_setting
load_dotenv(override=True)
INITIALIZED = False
if not get_setting().get("env_key") or not os.getenv(get_setting()["env_key"]):
    raise SystemExit(f"ERROR: {get_setting()['env_key']} not set (check your .env file).")
nvidia_key = os.getenv(get_setting()["env_key"])
nvidia_url = get_setting()["api_url"]
TIMEOUT = (get_setting()["timeout_connect"], get_setting()["timeout_read"])

headers = {
    "Authorization": f"Bearer {nvidia_key}",
    "Content-Type": "application/json",
}

payload = {
    "model": get_setting()["model"],
    "messages": [
        {"role": "system", "content": ""},
        {"role": "user", "content": ""}
    ],
    "stream": get_setting()["stream"],
    "chat_template_kwargs": {"enable_thinking": get_setting()["thinking"]},
}

class context_window:
    def __init__(self, system_message, max_len):
        self.system_message = {"role":"system", "content": system_message}
        self.history = []
        self.max_len = max_len
    def add(self, role, content):
        self.history.append({"role":role,"content":content})
    def build(self):
        return [self.system_message, *self.history]
    def context_len(self) -> int:
        c = len(self.system_message["content"])
        for msg in self.history:
            if "content" in msg: c += len(msg.get("content") or "")
            if "tool_calls" in msg: c += len(json.dumps(msg["tool_calls"]))
        return c
    def rollback(self,n):
        for i in range(n):
            self.history.pop()
    def compact(self):
        prompt = (
            "You are compressing a conversation into a state record for continued "
            "work. This is a compression task, not a response task. Do not answer any "
            "question appearing in the history — everything has already happened.\n\n"
            "If a `## Prior state (carried forward)` record appears in the input, carry "
            "it forward verbatim and update only where the new conversation contradicts "
            "or extends it.\n\n"
            "Preservation rules (strict):\n"
            "- Never paraphrase: quoted user statements, numeric values and exact ranges "
            "(keep `80-85%`, never round to `~80%`), file paths, function/variable "
            "names, config keys, error strings, and exact decision statements.\n"
            "- Degradation order when cutting length (preserve top, compress bottom): "
            "1) Exact identifiers & verbatim quotes -> "
            "2) Decisions -> "
            "3) Standing constraints -> "
            "4) Rationale (may compress to a single clause) -> "
            "5) Open threads (may compress to keywords) -> "
            "6) Uncertainty (drop once resolved or superseded).\n\n"
            "Output these sections in order. Omit genuinely empty ones.\n\n"
            "## Objective\n"
            "What the user is trying to accomplish. One or two sentences.\n\n"
            "## Changed since last record\n"
            "One or two lines listing what was added, updated, or intentionally "
            "removed since the prior record. Prevents silent deletion across passes.\n\n"
            "## Standing constraints\n"
            "Explicit instructions, preferences, and corrections the user has stated. "
            "These bind all future turns. Quote verbatim where wording carries meaning.\n\n"
            "## Decisions\n"
            "Format: [exact decision] — [rationale clause]. Include rejected "
            "alternatives and why they were rejected, so they aren't re-litigated later.\n\n"
            "## Current state\n"
            "Files created or modified, with paths and what changed. Commands run and "
            "their outcomes. Environment details that matter (versions, config, flags).\n\n"
            "## Exact identifiers\n"
            "Everything a paraphrase would corrupt: file paths, function and variable "
            "names, error strings, exact flag names, numeric values and ranges. "
            "Byte-for-byte.\n\n"
            "## Tools & integrations\n"
            "Active or planned tools, schemas, and permission rules. Keep empty/omitted "
            "until tools are introduced.\n\n"
            "## Open threads\n"
            "Unfinished work, unresolved questions, known bugs not yet addressed.\n\n"
            "## Uncertainty\n"
            "Max three items. Project-relevant ambiguities only (no meta-commentary "
            "about assistant visibility). Remove any item once resolved or superseded.\n\n"
            "Exclude: greetings, narration of how the conversation proceeded, and "
            "material that was explored and explicitly abandoned.\n\n"
            "Target roughly 10-15% of the original. If in doubt, preserve."
        )
        recent =[m for m in self.history[-get_setting()["context"]["compact_recent_keep"]:] if "tool_calls" not in m and m["role"]!="tool"]
        self.add("user",content=prompt)
        payload["messages"] = self.build()
        res = requests.post(url= nvidia_url,headers=headers,json=payload,timeout=TIMEOUT)
        if res.status_code != 200:                                                                                                             
            print(f"API error {res.status_code}: {res.text[:200]}")
            self.history.pop()
            return False
        res = res.json()
        bot_content = res["choices"][0]["message"]["content"]
        self.add("assistant",bot_content)
        self.history.clear()
        self.add("user", f"<COMPACTED_CONTEXT>\n{bot_content}\n</COMPACTED_CONTEXT>")
        self.add("assistant", "Understood.")
        self.history.extend(recent)
        return True

    
ctx = None
def init():
    global ctx, INITIALIZED
    INITIALIZED = True
    sys_msg = f"Be concise and precise.Long-lived facts should be saved with scratchpad before they're needed.\n\n{skill_index()}"
    ctx = context_window(system_message=sys_msg, max_len=get_setting()["context"]["max_len"])

def chat(content="hi", tier=None, max_steps=None):
    tier = get_setting()["chat"]["tier"] if tier is None else tier
    max_steps = get_setting()["chat"]["max_steps"] if max_steps is None else max_steps
    n_roll = 0
    try:
        if not INITIALIZED:
            init()
        if ctx.context_len() > ctx.max_len:
            f = ctx.compact()
            while f==False:
                f = ctx.compact()

        ctx.add("user", content=content)
        n_roll+=1
        try:
            for _ in range(0,max_steps):
                payload["messages"] = ctx.build()
                payload["tools"] = get_schemas()
                res = requests.post(url=nvidia_url, headers=headers, json=payload, timeout=TIMEOUT)
                if res.status_code != 200:                                      
                    ctx.rollback(n=n_roll)
                    return {"reasoning": "", "content": f"{res.status_code}: {res.text[:200]}"}
                
                msg = res.json()["choices"][0]["message"]
                tool_calls = msg.get("tool_calls")
                if not tool_calls:
                    bot_reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
                    bot_content = msg.get("content") or ""
                    ctx.add("assistant", bot_content)
                    return {"reasoning": bot_reasoning, "content": bot_content}
                ctx.history.append({
                    "role": "assistant",
                    "content": msg.get("content") or "",
                    "tool_calls": tool_calls,
                })
                n_roll+=1
                for call in tool_calls:
                    fn_name = call["function"]["name"]
                    fn_args = call["function"].get("arguments") or "{}"
                    sys.stdout.write(f"{interface.DIM}[tool] {fn_name}({fn_args}){interface.RESET}\n")
                    sys.stdout.flush()
                    result = dispatch(fn_name, fn_args, ALL_REGISTRY)
                    ctx.history.append({
                        "role": "tool",
                        "tool_call_id": call["id"],
                        "content": result,
                    })
                    n_roll+=1
        except KeyboardInterrupt:
            ctx.rollback(n=n_roll)
            return{"reasoning": "", "content": "user ended interaction"}
        
        ctx.add("assistant", "max tool steps reached")
        return {"reasoning": "", "content": "max tool steps reached"}
    
    except Exception as e:
        ctx.rollback(n=n_roll)
        return {"reasoning": "", "content": f"\033[33mERROR\033[0m {e}"}