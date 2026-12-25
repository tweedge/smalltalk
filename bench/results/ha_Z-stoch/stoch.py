import json, sys, time, urllib.request
base="http://127.0.0.1:8081"; tag=sys.argv[1]
b=json.load(open("/home/tweedge/bench-v120/ha_real_battery.json"))
res=[]
for c in b["cases"]:
    payload={"model":"LFM3-1.7B-QAD-Q4_0","messages":[{"role":"system","content":b["system"]}]+c["messages"],"tools":b["tools"],"stream":True,"parallel_tool_calls":True,"stream_options":{"include_usage":True},"max_tokens":256,"temperature":0.1,"seed":42}
    req=urllib.request.Request(base+"/v1/chat/completions",data=json.dumps(payload).encode(),headers={"Content-Type":"application/json"})
    text=[]; reas=[]; calls={}
    with urllib.request.urlopen(req,timeout=300) as r:
        for raw in r:
            line=raw.decode("utf-8","replace").strip()
            if not line.startswith("data: "): continue
            body=line[6:]
            if body=="[DONE]": break
            try: chunk=json.loads(body)
            except Exception: continue
            for ch in chunk.get("choices",[]):
                d=ch.get("delta",{})
                if d.get("content"): text.append(d["content"])
                if d.get("reasoning_content"): reas.append(d["reasoning_content"])
                for tc in d.get("tool_calls") or []:
                    i=tc.get("index",0); s=calls.setdefault(i,{"name":"","args":[]}); fn=tc.get("function") or {}
                    if fn.get("name"): s["name"]+=fn["name"]
                    if fn.get("arguments"): s["args"].append(fn["arguments"])
    res.append({"id":c["id"],"text":"".join(text),"reasoning":"".join(reas),"calls":[(calls[i]["name"],"".join(calls[i]["args"])) for i in sorted(calls)]})
open(f"/home/tweedge/campaign/z/results/Z-stoch-"+tag+"/"+sys.argv[2]+".json","w").write(json.dumps(res,indent=1))
