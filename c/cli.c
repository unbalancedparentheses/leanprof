/* Signal handling for the `leanprof` command itself (not linked into the
 * programs it profiles).
 *
 * `leanprof run` replaces a project's compiled objects with instrumented
 * ones while the program runs and puts the normal ones back afterwards.
 * Killed by Ctrl-C, `kill` or a closed terminal before that, it left the
 * instrumented objects in .lake/build, and a later plain `lake build` kept
 * them. While a child runs, INT, TERM and HUP are caught instead: TERM and
 * HUP (and an INT sent by another process; the terminal's Ctrl-C already
 * reaches the child, which is in the same process group) are passed on to
 * the child, the command waits for it, puts the normal build back, and exits
 * as if killed by the signal (128 + its number). `measure` and
 * `measure-pair` register each program they run the same way. A second
 * signal while nothing runs ends the command at once. */
#include <lean/lean.h>
#include <signal.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static volatile sig_atomic_t lpc_child, lpc_caught;

static void lpc_handler(int sig, siginfo_t *info, void *ctx) {
    (void)ctx;
    if (lpc_child == 0 && lpc_caught != 0) {
        signal(sig, SIG_DFL);
        raise(sig);
        return;
    }
    lpc_caught = sig;
    /* a terminal's INT has no sending process and reached the child already */
    if (lpc_child > 0 && (sig != SIGINT || (info != NULL && info->si_pid != 0))) kill((pid_t)lpc_child, sig);
}

/* Catch INT, TERM and HUP from now on, passing them to `pid` (0: no child). */
LEAN_EXPORT lean_obj_res leanprof_cli_guard(uint32_t pid, lean_obj_arg w) {
    (void)w;
    lpc_child = (sig_atomic_t)pid;
    static int installed;
    if (!installed) {
        installed = 1;
        struct sigaction sa;
        memset(&sa, 0, sizeof sa);
        sa.sa_sigaction = lpc_handler;
        sa.sa_flags = SA_SIGINFO | SA_RESTART;
        sigemptyset(&sa.sa_mask);
        sigaction(SIGINT, &sa, NULL);
        sigaction(SIGTERM, &sa, NULL);
        sigaction(SIGHUP, &sa, NULL);
    }
    return lean_io_result_mk_ok(lean_box(0));
}

/* The signal caught so far (0 if none). */
LEAN_EXPORT lean_obj_res leanprof_cli_caught(lean_obj_arg w) {
    (void)w;
    return lean_io_result_mk_ok(lean_box_uint32((uint32_t)lpc_caught));
}

/* The 1-minute load average without spawning sysctl (measure-pair reads it
 * after every pair); negative when unavailable. */
LEAN_EXPORT lean_obj_res leanprof_cli_loadavg(lean_obj_arg w) {
    (void)w;
    double l[1];
    return lean_io_result_mk_ok(lean_box_float(getloadavg(l, 1) == 1 ? l[0] : -1.0));
}

#ifdef __linux__
#include <errno.h>
#include <fcntl.h>
#include <linux/perf_event.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <sys/wait.h>

static int lpc_perf_open(pid_t pid, uint64_t config) {
    struct perf_event_attr pe;
    memset(&pe, 0, sizeof pe);
    pe.type = PERF_TYPE_HARDWARE;
    pe.size = sizeof pe;
    pe.config = config;
    pe.disabled = 1;
    pe.exclude_kernel = 1;
    pe.exclude_hv = 1;
    pe.inherit = 1;
    pe.enable_on_exec = 1;
    return (int)syscall(__NR_perf_event_open, &pe, pid, -1, -1, 0);
}
#endif

static lean_obj_res lpc_mk_perf_tuple(uint32_t code, uint64_t ins, uint64_t cyc) {
    lean_obj_res inner = lean_alloc_ctor(0, 2, 0);
    lean_ctor_set(inner, 0, lean_box_uint64(ins));
    lean_ctor_set(inner, 1, lean_box_uint64(cyc));
    lean_obj_res outer = lean_alloc_ctor(0, 2, 0);
    lean_ctor_set(outer, 0, lean_box_uint32(code));
    lean_ctor_set(outer, 1, inner);
    return outer;
}

/* Run `cmd args` with `extra_env` (`"K=V"` to set, `"K"` to unset), redirecting
 * stdout/stderr to `out_path`/`err_path`, and on Linux count user-space hardware
 * instructions and CPU cycles via `perf_event_open` (zero external tools).
 * Returns `(exit_code, instructions, cycles)` as `UInt32 × UInt64 × UInt64`;
 * when `perf_event_open` is unavailable (macOS, container restrictions, no PMU),
 * `instructions` and `cycles` are 0. */
LEAN_EXPORT lean_obj_res leanprof_cli_perf_run(
    b_lean_obj_arg cmd_obj, b_lean_obj_arg args_obj, b_lean_obj_arg env_obj,
    b_lean_obj_arg cwd_obj, b_lean_obj_arg out_obj, b_lean_obj_arg err_obj, lean_obj_arg w) {
    (void)w;
#ifndef __linux__
    (void)cmd_obj; (void)args_obj; (void)env_obj; (void)cwd_obj; (void)out_obj; (void)err_obj;
    return lean_io_result_mk_ok(lpc_mk_perf_tuple(0, 0, 0));
#else
    const char *cmd = lean_string_cstr(cmd_obj);
    const char *cwd = lean_string_cstr(cwd_obj);
    const char *out_path = lean_string_cstr(out_obj);
    const char *err_path = lean_string_cstr(err_obj);
    size_t nargs = lean_array_size(args_obj);
    size_t nenv = lean_array_size(env_obj);
    char **argv = (char **)calloc(nargs + 2, sizeof(char *));
    if (!argv) return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("out of memory")));
    argv[0] = (char *)cmd;
    for (size_t i = 0; i < nargs; i++)
        argv[i + 1] = (char *)lean_string_cstr(lean_array_get_core(args_obj, i));
    argv[nargs + 1] = NULL;

    int sync_pipe[2];
    if (pipe(sync_pipe) != 0) {
        free(argv);
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("pipe failed")));
    }

    pid_t pid = fork();
    if (pid < 0) {
        close(sync_pipe[0]); close(sync_pipe[1]); free(argv);
        return lean_io_result_mk_error(lean_mk_io_user_error(lean_mk_string("fork failed")));
    }
    if (pid == 0) {
        close(sync_pipe[1]);
        char go = 0;
        ssize_t r = read(sync_pipe[0], &go, 1);
        (void)r;
        close(sync_pipe[0]);
        int fd_in = open("/dev/null", O_RDONLY);
        if (fd_in >= 0) { dup2(fd_in, STDIN_FILENO); close(fd_in); }
        int fd_out = open(out_path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (fd_out >= 0) { dup2(fd_out, STDOUT_FILENO); close(fd_out); }
        int fd_err = open(err_path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
        if (fd_err >= 0) { dup2(fd_err, STDERR_FILENO); close(fd_err); }
        for (size_t i = 0; i < nenv; i++) {
            const char *kv = lean_string_cstr(lean_array_get_core(env_obj, i));
            const char *eq = strchr(kv, '=');
            if (eq) {
                size_t klen = (size_t)(eq - kv);
                char *k = (char *)malloc(klen + 1);
                if (k) { memcpy(k, kv, klen); k[klen] = '\0'; setenv(k, eq + 1, 1); free(k); }
            } else {
                unsetenv(kv);
            }
        }
        if (cwd && cwd[0] != '\0') {
            if (chdir(cwd) != 0) _exit(127);
        }
        execvp(cmd, argv);
        _exit(127);
    }

    close(sync_pipe[0]);
    lpc_child = (sig_atomic_t)pid;
    int fd_ins = lpc_perf_open(pid, PERF_COUNT_HW_INSTRUCTIONS);
    int fd_cyc = lpc_perf_open(pid, PERF_COUNT_HW_CPU_CYCLES);
    char go = 1;
    ssize_t wret = write(sync_pipe[1], &go, 1);
    (void)wret;
    close(sync_pipe[1]);

    int status = 0;
    while (waitpid(pid, &status, 0) < 0 && errno == EINTR) {}
    lpc_child = 0;
    free(argv);

    uint64_t ins = 0, cyc = 0;
    if (fd_ins >= 0) {
        if (read(fd_ins, &ins, sizeof ins) != (ssize_t)sizeof ins) ins = 0;
        close(fd_ins);
    }
    if (fd_cyc >= 0) {
        if (read(fd_cyc, &cyc, sizeof cyc) != (ssize_t)sizeof cyc) cyc = 0;
        close(fd_cyc);
    }
    uint32_t code = WIFEXITED(status) ? (uint32_t)WEXITSTATUS(status)
                  : (WIFSIGNALED(status) ? (uint32_t)(128 + WTERMSIG(status)) : 1u);
    return lean_io_result_mk_ok(lpc_mk_perf_tuple(code, ins, cyc));
#endif
}
