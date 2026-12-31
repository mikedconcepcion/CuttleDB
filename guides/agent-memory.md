# Give an AI agent a memory

> Version 1.1.0, described here, is not released yet: `pip install cuttledb` and `npm install cuttledb` still give 0.9.0. [Build it from source](https://mikedconcepcion.github.io/CuttleDB/index.md#install) until then.

An agent's memory is a table: what was said, who said it, when, and a vector that stands for its meaning. In CuttleDB
that table answers by word and by meaning in the same `SELECT`, and a note you delete is gone from both searches at
once, so the agent can't bring back what it was told to forget.

Start the server with a folder for its log, so the memory is still there after a restart:

```bash
mkdir data
./cuttledb-server --port 7780 --wal-dir ./data
```

## The whole program

It runs as it is. Its `embed` only counts words, to keep the example free of a model; put your own embedding model
there and set `SIZE` to the length of its vectors.

```python
import zlib
from datetime import datetime, timezone
from cuttledb import CuttleDB

SIZE = 64

def embed(text):
    v = [0.0] * SIZE
    for word in text.lower().split():
        v[zlib.crc32(word.encode()) % SIZE] += 1.0
    return v

db = CuttleDB.connect("127.0.0.1", 7780)
if int(db.info()["handles"]) == 0:
    db.open()                                  # the first run makes database 0; later runs find it
h = 0
db.sql(h, f"""CREATE TABLE IF NOT EXISTS memory
              (id INTEGER PRIMARY KEY, at DATETIME, user TEXT, body TEXT, meaning VECTOR({SIZE}))""")

def remember(user, body):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return db.sql(h, "INSERT INTO memory (at, user, body, meaning) VALUES (?, ?, ?, ?)",
                  [now, user, body, embed(body)]).last_id

def recall(user, question, k=3):
    return db.sql(h, """SELECT id, body FROM memory WHERE user = ?
                        ORDER BY meaning <=> ? LIMIT ?""", [user, embed(question), k]).rows

def recall_word(user, words, k=3):
    return db.sql(h, """SELECT id, body, SCORE() AS s FROM memory WHERE user = ? AND body MATCH ?
                        ORDER BY s DESC LIMIT ?""", [user, words, k]).rows

def forget(note):
    return db.sql(h, "DELETE FROM memory WHERE id = ?", [note]).changed

tea = remember("ana", "Ana drinks green tea in the morning")
remember("ana", "Ana moved to Cebu in March")
remember("ben", "Ben drinks coffee")

print(recall("ana", "what tea in the morning", k=1))     # the note about tea
print(recall_word("ana", "Cebu"))                        # the note about Cebu
forget(tea)
print(recall_word("ana", "tea"))                         # []
```
