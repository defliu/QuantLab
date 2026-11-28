# coding=gbk
# =============================================================
# QMT host package probe  v1.0
# BUILD_TAG: 20261128-1410
#
# PURPOSE
#   The QMT strategy host is Python 3.12.10 (proven 2026-11-28 via
#   cpython-312 pyc). Two package trees coexist:
#     <QMT>/bin.x64/python312/Lib/site-packages  -> pandas 3.0.2,
#                                                   numpy 2.4.4,
#                                                   pyarrow 23.0.1
#     <QMT>/bin.x64/Lib/site-packages            -> old cp36 wheels
#                                                   (pandas 0.22 ...)
#   Question: INSIDE the strategy process, which tree does
#   `import pandas` actually resolve to, and does it work?
#
# SAFETY BOUNDARY
#   imports + pure in-memory computation + print only.
#   NO file IO, NO network, NO subprocess.
#   (v3.1 of the old probe killed the client inside the file-IO
#    segment on 2026-10-26; this probe never goes there.)
#
# OUTPUT CHANNEL
#   print -> <QMT>/userdata/log/XtClient_FormulaOutput_<date>.log
#   Verify with:  grep HOSTPKG-DONE <log>
# =============================================================
import sys

BUILD_TAG = "20261128-1410"
_RAN = [False]


def _p(msg):
    try:
        print("[HOSTPKG] " + str(msg))
        sys.stdout.flush()
    except Exception:
        pass


def _probe_module(name):
    try:
        m = __import__(name)
    except Exception as e:
        _p("MOD %-8s FAIL  %s: %s" % (name, type(e).__name__, e))
        return None
    ver = getattr(m, "__version__", "?")
    loc = getattr(m, "__file__", "?")
    _p("MOD %-8s OK    version=%s" % (name, ver))
    _p("MOD %-8s       file=%s" % (name, loc))
    return m


def _exists(p):
    try:
        import os
        return os.path.isdir(p)
    except Exception:
        return None


def init(ContextInfo):
    if _RAN[0]:
        return
    _RAN[0] = True

    _p("=" * 60)
    _p("BUILD_TAG=%s" % BUILD_TAG)
    _p("sys.version    = %s" % sys.version.replace("\n", " "))
    _p("sys.executable = %s" % getattr(sys, "executable", "?"))
    _p("sys.prefix     = %s" % getattr(sys, "prefix", "?"))
    _p("sys.base_prefix= %s" % getattr(sys, "base_prefix", "?"))
    try:
        import os
        _p("os.getcwd()    = %s" % os.getcwd())
    except Exception as e:
        _p("os.getcwd()    FAIL %s" % e)

    _p("-" * 60)
    _p("sys.path entries (%d):" % len(sys.path))
    for i, p in enumerate(sys.path):
        tag = ""
        low = str(p).lower().replace("\\", "/")
        if "site-packages" in low:
            tag = "  [site-packages, isdir=%s]" % _exists(p)
        _p("  [%02d] %s%s" % (i, p, tag))

    _p("-" * 60)
    pd = _probe_module("pandas")
    np = _probe_module("numpy")
    pa = _probe_module("pyarrow")
    _probe_module("tushare")
    _probe_module("xtquant")

    _p("-" * 60)
    if np is not None:
        try:
            a = np.arange(10)
            _p("SMOKE numpy arange.sum()=%s dtype=%s" % (int(a.sum()), a.dtype))
        except Exception as e:
            _p("SMOKE numpy FAIL %s: %s" % (type(e).__name__, e))
        _p("SMOKE numpy has np.float_ = %s (numpy 2: False)" % hasattr(np, "float_"))

    if pd is not None:
        try:
            df = pd.DataFrame({"a": [1, 2, 3], "b": [4.0, 5.0, 6.0]})
            _p("SMOKE pandas DataFrame shape=%s sum(a)=%s"
               % (df.shape, int(df["a"].sum())))
            g = df.groupby("a", as_index=False)["b"].sum()
            _p("SMOKE pandas groupby rows=%s" % len(g))
        except Exception as e:
            _p("SMOKE pandas FAIL %s: %s" % (type(e).__name__, e))
        try:
            df2 = pd.DataFrame({"a": [1]})
            df2.append(df2)
            _p("SMOKE pandas DataFrame.append OK (unexpected on pandas 3)")
        except Exception as e:
            _p("SMOKE pandas DataFrame.append RAISES %s (expected on pandas 3)"
               % type(e).__name__)
        _p("SMOKE pandas read_parquet present=%s" % hasattr(pd, "read_parquet"))

    if pa is not None:
        try:
            import pyarrow.parquet as pq
            t = pa.table({"a": [1, 2, 3], "b": ["x", "y", "z"]})
            sink = pa.BufferOutputStream()
            pq.write_table(t, sink)
            buf = sink.getvalue()
            t2 = pq.read_table(pa.BufferReader(buf))
            _p("SMOKE pyarrow parquet roundtrip rows=%s bytes=%s"
               % (t2.num_rows, len(buf.to_pybytes())))
        except Exception as e:
            _p("SMOKE pyarrow FAIL %s: %s" % (type(e).__name__, e))
        if pd is not None:
            try:
                t = pa.table({"a": [1, 2, 3]})
                sink = pa.BufferOutputStream()
                import pyarrow.parquet as pq
                pq.write_table(t, sink)
                dfp = pd.read_parquet(pa.BufferReader(sink.getvalue()))
                _p("SMOKE pandas.read_parquet(pyarrow buffer) rows=%s" % len(dfp))
            except Exception as e:
                _p("SMOKE pandas.read_parquet FAIL %s: %s"
                   % (type(e).__name__, e))

    _p("HOSTPKG-DONE %s" % BUILD_TAG)
    _p("=" * 60)


def handlebar(ContextInfo):
    return