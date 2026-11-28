/*
 * Ultra-fast decide-hook IPC client for Ardia's hooks runner.
 *
 * Reads a decide event JSON object from stdin, forwards it over a local Unix
 * domain socket to ardia-space-router, and writes the JSON verdict to stdout.
 * Fails open with "null\n" if the daemon is unavailable or times out so Ardia
 * never stalls on navigation.
 */

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#define MAX_PAYLOAD 65536
#define DEFAULT_TIMEOUT_MS 215

static void fail_open(void) {
    static const char kNull[] = "null\n";
    ssize_t unused = write(STDOUT_FILENO, kNull, sizeof(kNull) - 1);
    (void)unused;
}

static int parse_timeout_ms(void) {
    const char *env = getenv("ARDIA_HOOK_TIMEOUT_MS");
    if (!env || !*env) {
        return DEFAULT_TIMEOUT_MS;
    }
    char *end = NULL;
    long val = strtol(env, &end, 10);
    if (!end || *end != '\0' || val < 10 || val > 5000) {
        return DEFAULT_TIMEOUT_MS;
    }
    return (int)val;
}

static int resolve_socket_path(char *buf, size_t buf_size) {
    const char *override = getenv("ARDIA_ROUTER_SOCK");
    if (override && *override) {
        int n = snprintf(buf, buf_size, "%s", override);
        return (n > 0 && (size_t)n < buf_size) ? 0 : -1;
    }
    const char *home = getenv("HOME");
    if (!home || !*home) {
        return -1;
    }
    int n = snprintf(buf, buf_size, "%s/.cache/ardia-space-router/router.sock", home);
    return (n > 0 && (size_t)n < buf_size) ? 0 : -1;
}

static int write_all(int fd, const char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            return -1;
        }
        off += (size_t)n;
    }
    return 0;
}

int main(void) {
    char req[MAX_PAYLOAD + 2];
    size_t req_len = 0;
    while (req_len < MAX_PAYLOAD) {
        ssize_t n = read(STDIN_FILENO, req + req_len, MAX_PAYLOAD - req_len);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            fail_open();
            return 0;
        }
        if (n == 0) {
            break;
        }
        req_len += (size_t)n;
    }
    if (req_len == 0) {
        fail_open();
        return 0;
    }
    if (req[req_len - 1] != '\n') {
        req[req_len++] = '\n';
    }

    struct sockaddr_un addr;
    memset(&addr, 0, sizeof(addr));
    addr.sun_family = AF_UNIX;
    if (resolve_socket_path(addr.sun_path, sizeof(addr.sun_path)) != 0) {
        fail_open();
        return 0;
    }

    int fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0) {
        fail_open();
        return 0;
    }

    int timeout_ms = parse_timeout_ms();
    struct timeval tv;
    tv.tv_sec = timeout_ms / 1000;
    tv.tv_usec = (timeout_ms % 1000) * 1000;
    (void)setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    (void)setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof(tv));

    if (connect(fd, (struct sockaddr *)&addr, sizeof(addr)) != 0) {
        close(fd);
        fail_open();
        return 0;
    }

    if (write_all(fd, req, req_len) != 0) {
        close(fd);
        fail_open();
        return 0;
    }
    (void)shutdown(fd, SHUT_WR);

    char resp[MAX_PAYLOAD];
    size_t resp_len = 0;
    while (resp_len < sizeof(resp) - 1) {
        ssize_t n = read(fd, resp + resp_len, sizeof(resp) - 1 - resp_len);
        if (n < 0) {
            if (errno == EINTR) {
                continue;
            }
            resp_len = 0;
            break;
        }
        if (n == 0) {
            break;
        }
        resp_len += (size_t)n;
    }
    close(fd);

    if (resp_len == 0) {
        fail_open();
        return 0;
    }
    if (write_all(STDOUT_FILENO, resp, resp_len) != 0) {
        return 0;
    }
    if (resp[resp_len - 1] != '\n') {
        const char nl = '\n';
        (void)write_all(STDOUT_FILENO, &nl, 1);
    }
    return 0;
}
