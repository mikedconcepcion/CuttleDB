/* The engine image the library carries (host/build.sh writes it as engine_img.c, as the server's). */
#include "cdb.h"

extern const unsigned char ENGINE_IMG[];
extern const size_t ENGINE_IMG_N;

int cdb_init_builtin(int jit) { return cdb_init_mem(ENGINE_IMG, ENGINE_IMG_N, jit); }
