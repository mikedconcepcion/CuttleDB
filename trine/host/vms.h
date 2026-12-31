/* The engine's image, its compiled code and the VMs that run it, shared by the contexts of every thread. A part of
 * cdb.c, in a file of its own: it uses that file's TBIN, NTBIN, USEJIT and the contexts' lock. */
#ifdef _WIN32
typedef HANDLE EngThread;
#else
typedef pthread_t EngThread;
#endif

/* The engine's image and its compiled code, one for every context made since cdb_init (
 * several VMs may run at once on one image and one JIT). cdb_init_mem loads the image; the first context compiles
 * it; cdb_free frees both, after the contexts. A second cdb_init with no cdb_free between keeps the earlier one
 * for the contexts that still run on it. */
typedef struct VmSlot { TrineVM *vm; const TrineJit *jit; int free; } VmSlot;    /* jit: what vm was made with */
typedef struct Eng {
    TrineImage *img; TrineJit *jit; int built;
    VmSlot **slots; int nslot, capslot;     /* Every VM made on this image, held or free */
    int late, thread;                       /* 1 while a thread compiles it; one was started */
    EngThread th;
    struct Eng *older;
} Eng;
static Eng *ENG;
static Eng *eng_of(const Ctx *c) { Eng *e = ENG; while (e && e->img != c->img) e = e->older; return e; }
static int slot_claim(VmSlot *s)
{
    int one = 1;
    return __atomic_compare_exchange_n(&s->free, &one, 0, 0, __ATOMIC_ACQ_REL, __ATOMIC_RELAXED);
}

/* VMs are lent. Every line resets its VM and nothing stays lent to it between lines (run), so a VM carries
 * nothing from one line to the next: a context takes one when it has a line to run and gives it back when its
 * thread waits (cdb_thread_idle), ends (cdb_thread_done) or finishes a batch (cdbi_worker). A context inside a
 * transaction keeps its VM, so its ROLLBACK at a disconnect never waits on memory.
 * Giving back marks the VM free; it stays the context's home. Taking claims the home VM again if no one took it
 * meanwhile (no lock: a busy connection keeps running on the same VM), else the first free VM, else a new one.
 * vm_take: 0 when the system gives no memory for a VM: the caller's line is answered NOMEM_ERR, and
 * nothing exits. */
#define NOMEM_ERR "-ERR memory\r\n"
static int vm_take(Ctx *c)
{
    if (c->vm) return 1;
    VmSlot *s = c->home;
    if (s && slot_claim(s)) { c->vm = s->vm; return 1; }
    s = NULL;
    cx_list_lock();
    Eng *e = eng_of(c);
    for (int i = 0; e && i < e->nslot && !s; i++) {
        VmSlot *v = e->slots[i];
        if (v->jit == c->jit && slot_claim(v)) s = v;
    }
    cx_list_unlock();
    if (!s) {
        s = calloc(1, sizeof *s);
        if (!s || trine_vm_new(&s->vm, c->img, NULL, c->jit, NULL)) {
            free(s);
            return 0;
        }
        s->jit = c->jit;
        cx_list_lock();
        e = eng_of(c);
        if (e && e->nslot == e->capslot) {
            int cap = e->capslot ? e->capslot * 2 : 16;
            VmSlot **v = realloc(e->slots, sizeof *v * (size_t)cap);
            if (v) { e->slots = v; e->capslot = cap; } else e = NULL;
        }
        if (e) e->slots[e->nslot++] = s;
        cx_list_unlock();
        if (!e) { trine_vm_free(s->vm); free(s); return 0; }
    }
    c->home = s; c->vm = s->vm;
    return 1;
}
static void vm_give(Ctx *c)
{
    if (!c->vm) return;
    c->vm = NULL;
    __atomic_store_n(&c->home->free, 1, __ATOMIC_RELEASE);
}

/* ---- Lines run, interpreted, while a thread compiles the engine -------------------------------------
 * A context made meanwhile has no JIT (Ctx.late). At its next line after the engine is there (late_over) it gives its
 * VM back and takes one that runs the compiled engine: a VM carries nothing from line to line (above). Inside a
 * transaction it keeps the VM it has. The VMs that interpret stay the engine's until cdb_free, and no one takes
 * them again. */
static int LATE;
void cdb_compile_late(int on) { LATE = on; }

static void late_compile(Eng *e)
{
    e->jit = trine_jit_build(e->img);
    e->built = e->jit != NULL;
    __atomic_store_n(&e->late, 0, __ATOMIC_RELEASE);
}
#ifdef _WIN32
static DWORD WINAPI late_main(LPVOID e) { late_compile(e); return 0; }
static int late_thread(Eng *e) { return (e->th = CreateThread(NULL, 0, late_main, e, 0, NULL)) != NULL; }
static void late_yield(void) { SwitchToThread(); }
static void late_join(Eng *e) { if (e->thread) { WaitForSingleObject(e->th, INFINITE); CloseHandle(e->th); } }
#else
static void *late_main(void *e) { late_compile(e); return NULL; }
static int late_thread(Eng *e) { return !pthread_create(&e->th, NULL, late_main, e); }
static void late_yield(void) { sched_yield(); }
static void late_join(Eng *e) { if (e->thread) pthread_join(e->th, NULL); }
#endif
static void late_start(Eng *e)              /* no thread to be had: the first line compiles */
{
    if (!LATE || !USEJIT || !e) return;
    e->late = 1;
    e->thread = late_thread(e);
    if (!e->thread) e->late = 0;
}

/* A large snapshot waits for the engine, which is there within 25 ms of the start. That pays from about 33,000 rows on,
 * 7 to 14 MB for rows of 220 to 440 bytes, later for longer ones; below it a LOAD at once is up to 17 ms quicker. */
#define LATE_LOAD (16L << 20)
static void late_large(const char *line)
{
    if (!LATE || strncmp(line, "LOAD ", 5)) return;
    cx_list_lock();
    Eng *e = ENG;
    cx_list_unlock();
    if (!e || !__atomic_load_n(&e->late, __ATOMIC_ACQUIRE)) return;
    FILE *f = fopen(line + 5, "rb");
    long n = f && !fseek(f, 0, SEEK_END) ? ftell(f) : 0;    /* -1: more than a long holds */
    if (f) fclose(f);
    if (n < 0 || n > LATE_LOAD) while (__atomic_load_n(&e->late, __ATOMIC_ACQUIRE)) late_yield();
}

static void late_over(Ctx *c)
{
    if (c->in_tx) return;
    cx_list_lock();
    Eng *e = eng_of(c);
    cx_list_unlock();
    if (!e || __atomic_load_n(&e->late, __ATOMIC_ACQUIRE)) return;
    c->late = 0;
    if (!e->jit) return;                    /* it could not be compiled */
    VmSlot *was = c->home;
    int held = c->vm != NULL;
    c->jit = e->jit; c->home = NULL; c->vm = NULL;
    if (vm_take(c)) { if (held) __atomic_store_n(&was->free, 1, __ATOMIC_RELEASE); return; }
    c->jit = NULL; c->home = was; c->vm = held ? was->vm : NULL;    /* no memory for another VM: as it was */
}
