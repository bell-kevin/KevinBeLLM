import json
def render(messages, think=False):
    text = ""
    for i, m in enumerate(messages):
        role, content = m["role"], m.get("content") or ""
        if role == "tool":
            if messages[i - 1]["role"] != "tool": text += "<|im_start|>user"
            text += f"\n<tool_response>\n{content}\n</tool_response>"
            if i + 1 == len(messages) or messages[i + 1]["role"] != "tool": text += "<|im_end|>\n"
            continue
        for call in m.get("tool_calls") or []:
            f = call["function"]; args = f["arguments"]; args = json.loads(args) if isinstance(args, str) else args
            content += f"\n<tool_call>\n<function={f['name']}>\n" + "".join(f"<parameter={k}>\n{v if isinstance(v, str) else json.dumps(v)}\n</parameter>\n" for k, v in args.items()) + "</function>\n</tool_call>"
        text += f"<|im_start|>{role}\n{content.strip()}<|im_end|>\n"
    return text + ("<|im_start|>assistant\n<think>\n" if think else "<|im_start|>assistant\n<think>\n\n</think>\n\n")
