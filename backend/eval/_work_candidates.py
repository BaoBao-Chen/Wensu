# -*- coding: utf-8 -*-
import json, pathlib
p = pathlib.Path(r"F:\project\Wensu\backend\eval\results\scanned_chunks_dump.jsonl")
rows = [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
PREFIX = {
    "b9f6984397e5": ["0570d8945f847", "edb6ee715dd5b", "7fc9ad6c1c53e", "f0dcb00c43d08",
                     "90ba0de1d593c", "b39c771d0cdc7", "bd0fe5306230e"],
    "4556c3ac35cb": ["ffd0feb1e37ac", "5a7889fef1f18", "022bbd8378ad2", "86a6c3ef0acfb",
                     "fd947de8d1d88", "ee32354e366a4", "79506e853a8ec"],
    "dcc566739fc2": ["472cbb017f01b", "749b3739c2e8b", "fe9c99e02eea2", "cbffcbda8c810",
                     "ade5a4de4edaccda", "49174b61e28d2", "5aca8358dd5d0296"],
    "fa6512869e40": ["ef1c72dffbcc4255", "e8619c17864f7b94", "9284bb1be4308429", "e57f897cd5f593e6",
                     "ea0133df0bee124d", "207389bef50a1fe4", "13aebb586263fc97", "254cca4cb7887492",
                     "bbb306b50607c748", "c458e09e81e47e62"],
}
for did, prefs in PREFIX.items():
    print("====", did)
    for j in rows:
        if j["doc_id"] != did:
            continue
        for pr in prefs:
            if j["chunk_id"].startswith(pr):
                print(f"-- {j['chunk_id']} p={j['page_start']} sec={j['section_id']}")
                print(f"   path={j['section_path']}")
                print("   " + j["text"].replace("\n", " ")[:400])
                print()
