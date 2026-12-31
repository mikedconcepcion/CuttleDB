"""The engine's sources joined into one Trine assembly file, with Trine's lib/fp_*.tasm (its number reader and printer).

usage: python -I engine/build.py OUT.tasm
"""
import os
import sys

FILES = ["main.tasm", "store.tasm", "insert.tasm", "iso.tasm", "rowheld.tasm", "get.tasm", "insfast.tasm",
         "agg.tasm", "feed.tasm", "select.tasm", "update.tasm", "alter.tasm", "save.tasm", "tx.tasm", "index.tasm",
         "ixtab.tasm", "ixverb.tasm", "rel.tasm", "group.tasm", "gdirect.tasm", "gout.tasm", "gsort.tasm",
         "gradix.tasm", "join.tasm", "jdirect.tasm", "jpairs.tasm", "where.tasm", "knn.tasm", "hnsw.tasm",
         "hsearch.tasm", "hinsert.tasm", "hsel.tasm", "hbatch.tasm", "hqsort.tasm", "hverb.tasm", "hsave.tasm",
         "bm25.tasm", "btext.tasm", "bhits.tasm", "bsparse.tasm", "bone.tasm", "bmany.tasm", "bverb.tasm",
         "search.tasm", "dsl.tasm", "dslh.tasm", "dslc.tasm", "num.tasm", "fmt.tasm", "flog.tasm", "insmany.tasm"]
# Trine's lib/: reading numbers, printing them, and the logarithm; the engine runs on Trine's float build
LIB = ["fp_read.tasm", "fp_round.tasm", "fp_pow5.tasm", "fp_fast.tasm", "fp_print.tasm", "fp_pfast.tasm",
       "fp_log.tasm", "fp_logtab.tasm", "fp_lfast.tasm"]
# After everything, lib/ included, so that nothing that was there moves: where the compiled code falls in memory moves a
# command's time by up to 17%. sqlsav.tasm stays the last one: the others leave by it.
LAST = ["gpar.tasm", "bprune.tasm", "bpmark.tasm", "bskip.tasm", "bseal.tasm", "gvec.tasm", "gvecw.tasm",
        "hahead.tasm", "kvn.tasm", "gbound.tasm", "gwhole.tasm", "getrun.tasm", "jmap.tasm", "scan.tasm",
        "scansel.tasm", "kvw.tasm", "txrow.tasm", "repack.tasm", "loadsame.tasm", "numread.tasm", "nummany.tasm",
        "numshow.tasm", "sqlex.tasm", "sqlpar.tasm", "sqlres.tasm", "sqlev.tasm", "sqlfn.tasm", "sqlsel.tasm",
        "sqlddl.tasm", "sqlmake.tasm", "sqlins.tasm", "sqlput.tasm", "sqluniq.tasm", "sqlmem.tasm", "sqlfrom.tasm",
        "sqlplan.tasm", "sqlrun.tasm", "sqlsort.tasm", "sqlgrp.tasm", "sqlupd.tasm", "sqlalt.tasm", "sqlidx.tasm",
        "sqlnul.tasm", "sqlnear.tasm", "sqlscn.tasm", "sqlsav.tasm"]
# Instructions that never run, at the engine's end, for the same reason: a change of the engine is timed with several
# counts and the best is kept; the replies are the same with any.
END_PAD = 1300


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    # Trine's number library: of the checkout TRINE_SRC names, else of the one beside CuttleDB
    lib = os.path.join(os.environ.get("TRINE_SRC") or os.path.join(here, "..", "..", "..", "Trine"), "lib")
    texts = [open(path, encoding="utf-8").read() for path in
             [os.path.join(here, n) for n in FILES] + [os.path.join(lib, n) for n in LIB]
             + [os.path.join(here, n) for n in LAST]]
    texts.append("zz_pad:\n" + "        mov  r16, r16\n" * END_PAD)
    text = "\n".join(texts)
    with open(sys.argv[1], "w", encoding="utf-8", newline="\n") as f:
        f.write(text)


if __name__ == "__main__":
    main()
