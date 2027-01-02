// macOS supervisor for the bundled local service. stdin is the owner's
// lifetime pipe. fd 3 goes straight to Python, fd 4 carries only its PID.
#include <errno.h>
#include <fcntl.h>
#include <libproc.h>
#include <signal.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
typedef struct proc_bsdinfo Identity;

static int inspect(pid_t pid, Identity *info) {
    return pid > 1 && proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, info, sizeof(*info)) == sizeof(*info);
}

static int same_process(const Identity *original) {
    Identity now;
    return inspect(original->pbi_pid, &now) &&
        now.pbi_start_tvsec == original->pbi_start_tvsec &&
        now.pbi_start_tvusec == original->pbi_start_tvusec;
}

// Enumerate the private group and then the children of each frozen member.
// A worker may have started a session of its own. Validate the relationship
// again after enumeration and the birth time before the final signal.
static void collect(pid_t owner, int group, Identity **rows, size_t *count) {
    int (*list)(pid_t, void *, int) = group ? proc_listpgrppids : proc_listchildpids;
    // libproc returns PID counts but accepts the buffer size in bytes.
    int capacity = list(owner, NULL, 0);
    if (capacity <= 0) return;
    capacity += 32;
    pid_t *ids = calloc(capacity, sizeof(pid_t));
    if (!ids) return;
    int used = list(owner, ids, capacity * sizeof(pid_t));
    for (int i = 0; i < used && i < capacity; i++) {
        Identity candidate;
        if (!inspect(ids[i], &candidate)) continue;
        if ((group ? candidate.pbi_pgid : candidate.pbi_ppid) != (unsigned)owner) continue;
        size_t j = 0;
        while (j < *count && (*rows)[j].pbi_pid != candidate.pbi_pid) j++;
        if (j < *count) continue;
        Identity *next = realloc(*rows, (*count + 1) * sizeof(Identity));
        if (!next) break;
        *rows = next;
        if (kill(ids[i], SIGSTOP) == 0) next[(*count)++] = candidate;
    }
    free(ids);
}

static void stop_tree(pid_t root) {
    // Do not reap the direct child until after cleanup. Its PID (and thus
    // our private group ID) cannot be recycled while we still signal it.
    kill(-root, SIGSTOP);
    Identity *rows = NULL;
    size_t count = 0;
    collect(root, 1, &rows, &count);
    for (size_t i = 0; i < count; i++) {
        pid_t pid = rows[i].pbi_pid;
        if (same_process(&rows[i])) collect(pid, 0, &rows, &count);
    }
    while (count) {
        Identity *row = &rows[--count];
        if (same_process(row) && kill(row->pbi_pid, SIGKILL) < 0 && errno != ESRCH)
            kill(row->pbi_pid, SIGCONT);
    }
    free(rows);
    kill(-root, SIGKILL);
    kill(root, SIGKILL);
}

static int observe(int queue, int kind, pid_t id, int flags) {
    struct kevent change;
    EV_SET(&change, id, kind, EV_ADD, flags, 0, NULL);
    return kevent(queue, &change, 1, NULL, 0, NULL);
}

int main(int argc, char **argv) {
    pid_t owner = getppid();
    if (argc < 3 || owner <= 1 || owner != atoi(argv[1])) return 1;
    int queue = kqueue();
    if (queue < 0 || fcntl(queue, F_SETFD, FD_CLOEXEC) < 0 ||
        fcntl(4, F_SETFD, FD_CLOEXEC) < 0 ||
        observe(queue, EVFILT_PROC, owner, NOTE_EXIT) < 0 ||
        observe(queue, EVFILT_READ, STDIN_FILENO, 0) < 0 ||
        observe(queue, EVFILT_SIGNAL, SIGTERM, 0) < 0 ||
        observe(queue, EVFILT_SIGNAL, SIGINT, 0) < 0) return 1;
    signal(SIGINT, SIG_IGN);
    signal(SIGTERM, SIG_IGN);
    signal(SIGPIPE, SIG_IGN);
    posix_spawnattr_t attr;
    posix_spawn_file_actions_t actions;
    sigset_t defaults;
    sigemptyset(&defaults);
    sigaddset(&defaults, SIGTERM);
    sigaddset(&defaults, SIGINT);
    sigaddset(&defaults, SIGPIPE);
    if (posix_spawnattr_init(&attr) || posix_spawn_file_actions_init(&actions) ||
        posix_spawnattr_setflags(&attr, POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSIGDEF) ||
        posix_spawnattr_setpgroup(&attr, 0) || posix_spawnattr_setsigdefault(&attr, &defaults) ||
        posix_spawn_file_actions_addopen(&actions, 0, "/dev/null", O_RDONLY, 0)) return 1;
    if (getppid() != owner) return 1;
    pid_t child;
    int error = posix_spawn(&child, argv[2], &actions, &attr, argv + 2, environ);
    if (error) { errno = error; perror("backend spawn"); return 1; }
    close(3);
    int result = 1;
    if (observe(queue, EVFILT_PROC, child, NOTE_EXIT) == 0 && dprintf(4, "%d\n", child) > 0) {
        close(4);
        struct kevent event;
        int n;
        do { n = kevent(queue, NULL, 0, &event, 1, NULL); } while (n < 0 && errno == EINTR);
        if (n == 1) result = 0;
    }
    stop_tree(child);
    int status;
    while (waitpid(child, &status, 0) < 0) if (errno != EINTR) return 1;
    return WIFEXITED(status) ? WEXITSTATUS(status) : result;
}
