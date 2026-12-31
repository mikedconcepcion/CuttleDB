/* host/pflock.h: the store's lock on Windows. Many readers or one writer, and neither kind starves the
 * other. A reader that finds a writer there, waiting or writing, lets one write pass and then goes in, ahead of the
 * writers still waiting. A writer waits for the readers that are in; readers that come meanwhile wait for it.
 * (Phase-fair, after Brandenburg and Anderson's ticket lock. Writers among themselves take a slim lock that they
 * try awake first, where a running thread may pass a sleeper.)
 *
 * rin counts the readers that came in and rout those that left, each times PF_RD. A writer sets its two low bits
 * in rin (there, and which of two phases) and takes what rin was: the readers it must see leave, rout equal to it.
 * A reader that read those bits on its way in waits until they are others: nought when that writer is done, or the
 * next writer's, whose phase differs and who waits for this reader. A wait is tried PF_SPINS times awake, then
 * slept: the sleeper counts itself in `asleep` before it looks again under m, and the one who ends a wait changes
 * the counter first and reads `asleep` after, so one of the two always sees the other. */
#ifndef CDB_PFLOCK_H
#define CDB_PFLOCK_H
#include <windows.h>

#ifndef PF_SPINS
#define PF_SPINS 400
#endif
#define PF_RD 0x100u
#define PF_WR 0x2u
#define PF_BITS 0x3u

typedef struct PfLock {
    _Alignas(64) unsigned rin;
    _Alignas(64) unsigned rout;
    _Alignas(64) SRWLOCK wm;            /* one writer at a time */
    unsigned phase;                     /* under wm */
    _Alignas(64) int asleep;            /* threads that sleep or are about to */
    SRWLOCK m;                          /* m and cv: the sleepers */
    CONDITION_VARIABLE cv;
} PfLock;
#define PFLOCK_INIT { 0, 0, SRWLOCK_INIT, 0, 0, SRWLOCK_INIT, CONDITION_VARIABLE_INIT }

/* Is the wait over? A writer's: the readers it found have left. A reader's: the writer's bits it found are gone. */
static inline int pf_over(PfLock *l, int writer, unsigned v)
{
    return writer ? __atomic_load_n(&l->rout, __ATOMIC_SEQ_CST) == v
                  : (__atomic_load_n(&l->rin, __ATOMIC_SEQ_CST) & PF_BITS) != v;
}
static inline void pf_wait(PfLock *l, int writer, unsigned v)
{
    for (int i = 0; i < PF_SPINS; i++) { if (pf_over(l, writer, v)) return; YieldProcessor(); }
    __atomic_add_fetch(&l->asleep, 1, __ATOMIC_SEQ_CST);
    AcquireSRWLockExclusive(&l->m);
    while (!pf_over(l, writer, v)) SleepConditionVariableSRW(&l->cv, &l->m, INFINITE, 0);
    ReleaseSRWLockExclusive(&l->m);
    __atomic_sub_fetch(&l->asleep, 1, __ATOMIC_SEQ_CST);
}
static inline void pf_wake(PfLock *l)
{
    if (!__atomic_load_n(&l->asleep, __ATOMIC_SEQ_CST)) return;
    AcquireSRWLockExclusive(&l->m);     /* a sleeper that looked before the change is asleep by now */
    ReleaseSRWLockExclusive(&l->m);
    WakeAllConditionVariable(&l->cv);
}
static inline void pf_rd_lock(PfLock *l)
{
    unsigned w = __atomic_fetch_add(&l->rin, PF_RD, __ATOMIC_SEQ_CST) & PF_BITS;
    if (w) pf_wait(l, 0, w);
}
static inline void pf_rd_unlock(PfLock *l)
{
    __atomic_add_fetch(&l->rout, PF_RD, __ATOMIC_SEQ_CST);
    pf_wake(l);
}
static inline void pf_wr_lock(PfLock *l)
{
    for (int i = 0; !TryAcquireSRWLockExclusive(&l->wm); i++) {
        if (i >= PF_SPINS) { AcquireSRWLockExclusive(&l->wm); break; }
        YieldProcessor();
    }
    l->phase ^= 1;
    unsigned in = __atomic_fetch_add(&l->rin, PF_WR | l->phase, __ATOMIC_SEQ_CST);
    pf_wait(l, 1, in);
}
static inline void pf_wr_unlock(PfLock *l)
{
    __atomic_and_fetch(&l->rin, ~PF_BITS, __ATOMIC_SEQ_CST);
    pf_wake(l);
    ReleaseSRWLockExclusive(&l->wm);
}
#endif
