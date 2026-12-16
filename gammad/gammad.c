// Holds a gamma ramp on every output (wlr-gamma-control) so the display
// popup can adjust contrast, gamma, colour temperature, dimming and invert.
// Settings come from ~/.config/swaybar/display-state (key=value lines);
// SIGUSR1 rereads them. Killing the daemon restores normal colours.
#define _GNU_SOURCE
#include <errno.h>
#include <math.h>
#include <poll.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/signalfd.h>
#include <sys/wait.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <wayland-client.h>

#include "wlr-gamma-control-unstable-v1-client-protocol.h"

struct settings {
    double contrast;     // 0.5 .. 1.5, 1 = unchanged
    double gamma;        // 0.5 .. 2.0, 1 = unchanged
    double temperature;  // 2500 .. 6500 K, 6500 = unchanged
    double dim;          // 0.3 .. 1.0, 1 = unchanged
    int invert;
    int autotemp;        // follow gammastep's day/night schedule instead of temperature
};

// gammastep schedule, from `gammastep -p` (print mode, never touches the screen).
static struct {
    int ok;
    double temperature, brightness;
    char period[64];
} sched;

struct output {
    struct wl_output *wl;
    struct zwlr_gamma_control_v1 *ctl;
    uint32_t name;
    char connector[64];
    double brightness;   // per-output multiplier, independent of picture presets
    uint32_t size;
    int failed;
    struct output *next;
};

static struct zwlr_gamma_control_manager_v1 *manager;
static struct output *outputs;
static struct settings cur = {1, 1, 6500, 1, 0, 0};
static char state_path[512], status_path[512], gammastep_config[512];

static double clamp(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }

static void load_settings(void) {
    struct settings s = {1, 1, 6500, 1, 0, 0};
    for (struct output *o = outputs; o; o = o->next) o->brightness = 1;
    FILE *f = fopen(state_path, "r");
    if (f) {
        char line[256], key[96];
        double val;
        while (fgets(line, sizeof line, f)) {
            if (sscanf(line, " %95[^=]=%lf", key, &val) != 2 || !isfinite(val)) continue;
            if (!strcmp(key, "contrast")) s.contrast = val;
            else if (!strcmp(key, "gamma")) s.gamma = val;
            else if (!strcmp(key, "temperature")) s.temperature = val;
            else if (!strcmp(key, "dim")) s.dim = val;
            else if (!strcmp(key, "invert")) s.invert = val != 0;
            else if (!strcmp(key, "auto")) s.autotemp = val != 0;
            else if (!strncmp(key, "brightness.", 11)) {
                for (struct output *o = outputs; o; o = o->next)
                    if (*o->connector && !strcmp(key + 11, o->connector))
                        o->brightness = clamp(val, 10, 100) / 100;
            }
        }
        fclose(f);
    }
    // Clamp so a bad file can never black out the screen.
    s.contrast = clamp(s.contrast, 0.5, 1.5);
    s.gamma = clamp(s.gamma, 0.5, 2.0);
    s.temperature = clamp(s.temperature, 1500, 6500);
    s.dim = clamp(s.dim, 0.3, 1.0);
    cur = s;
}

// Ask gammastep what its config.ini schedule wants right now.
static void read_schedule(void) {
    sched.ok = 0;
    double temp = 0, bright = 1;
    char period[64] = "", line[256];
    // Not popen(): the child must not inherit our blocked signals.
    int pipefd[2];
    if (pipe2(pipefd, O_CLOEXEC) < 0) return;
    pid_t pid = fork();
    if (pid == 0) {
        sigset_t none;
        sigemptyset(&none);
        sigprocmask(SIG_SETMASK, &none, NULL);
        dup2(pipefd[1], STDOUT_FILENO);
        dup2(pipefd[1], STDERR_FILENO);
        execlp("timeout", "timeout", "5", "gammastep", "-p", "-c", gammastep_config, (char *)NULL);
        _exit(127);
    }
    close(pipefd[1]);
    if (pid < 0) { close(pipefd[0]); return; }
    FILE *p = fdopen(pipefd[0], "r");
    int status = -1;
    while (p && fgets(line, sizeof line, p)) {
        char *s;
        if ((s = strstr(line, "Color temperature: "))) temp = atof(s + 19);
        else if ((s = strstr(line, "Brightness: "))) bright = atof(s + 12);
        else if ((s = strstr(line, "Period: "))) {
            snprintf(period, sizeof period, "%s", s + 8);
            period[strcspn(period, "\n")] = 0;
        }
    }
    if (p) fclose(p); else close(pipefd[0]);
    waitpid(pid, &status, 0);
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0 || temp <= 0) return;
    sched.ok = 1;
    sched.temperature = clamp(temp, 1500, 6500);
    sched.brightness = clamp(bright, 0.3, 1.0);
    snprintf(sched.period, sizeof sched.period, "%s", period);
}

static int scheduled(void) { return cur.autotemp && sched.ok; }

// Blackbody white point, normalised so 6500 K = (1, 1, 1).
static void white_point(double kelvin, double rgb[3]) {
    double t = kelvin / 100.0, r, g, b;
    r = t <= 66 ? 255 : 329.698727446 * pow(t - 60, -0.1332047592);
    g = t <= 66 ? 99.4708025861 * log(t) - 161.1195681661
                : 288.1221695283 * pow(t - 60, -0.0755148492);
    b = t >= 66 ? 255 : t <= 19 ? 0 : 138.5177312231 * log(t - 10) - 305.0447927307;
    double ref_g = 99.4708025861 * log(65.0) - 161.1195681661;  // 6500 K
    double ref_b = 138.5177312231 * log(55.0) - 305.0447927307;
    rgb[0] = clamp(r / 255, 0, 1);
    rgb[1] = clamp(g / ref_g, 0, 1);
    rgb[2] = clamp(b / ref_b, 0, 1);
}

static void write_status(void) {
    int held = 0, failed = 0;
    for (struct output *o = outputs; o; o = o->next) {
        if (o->failed) failed++;
        else if (o->size) held++;
    }
    int fd = open(status_path, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return;
    FILE *f = fdopen(fd, "w");
    if (!f) { close(fd); return; }
    fprintf(f, "held=%d\nfailed=%d\n", held, failed);
    for (struct output *o = outputs; o; o = o->next)
        if (*o->connector && o->size && !o->failed)
            fprintf(f, "brightness.%s=%.0f\n", o->connector, o->brightness * 100);
    if (cur.autotemp)
        fprintf(f, "schedule=%s\nperiod=%s\ntemp=%.0f\nbrightness=%.2f\n",
                sched.ok ? "ok" : "error", sched.period, sched.temperature, sched.brightness);
    fclose(f);
}

static void apply(struct output *o) {
    if (!o->ctl || !o->size || o->failed) return;
    size_t n = o->size, bytes = n * 3 * sizeof(uint16_t);
    int fd = memfd_create("gamma", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, bytes) < 0) { if (fd >= 0) close(fd); return; }
    uint16_t *t = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (t == MAP_FAILED) { close(fd); return; }
    double wp[3];
    white_point(scheduled() ? sched.temperature : cur.temperature, wp);
    double dim = o->brightness * cur.dim * (scheduled() ? sched.brightness : 1);
    for (size_t i = 0; i < n; i++) {
        double v = n > 1 ? (double)i / (n - 1) : 0;
        if (cur.invert) v = 1 - v;
        v = clamp((v - 0.5) * cur.contrast + 0.5, 0, 1);
        v = pow(v, 1.0 / cur.gamma) * dim;
        for (int c = 0; c < 3; c++)
            t[c * n + i] = (uint16_t)(clamp(v * wp[c], 0, 1) * 65535 + 0.5);
    }
    munmap(t, bytes);
    zwlr_gamma_control_v1_set_gamma(o->ctl, fd);
    close(fd);
}

static void gamma_size(void *data, struct zwlr_gamma_control_v1 *ctl, uint32_t size) {
    (void)ctl;
    struct output *o = data;
    o->size = size;
    apply(o);
    write_status();
}

static void gamma_failed(void *data, struct zwlr_gamma_control_v1 *ctl) {
    struct output *o = data;
    o->failed = 1;
    zwlr_gamma_control_v1_destroy(ctl);
    o->ctl = NULL;
    write_status();
}

static const struct zwlr_gamma_control_v1_listener gamma_listener = {gamma_size, gamma_failed};

static void take_control(struct output *o) {
    if (o->ctl || !manager) return;
    o->ctl = zwlr_gamma_control_manager_v1_get_gamma_control(manager, o->wl);
    zwlr_gamma_control_v1_add_listener(o->ctl, &gamma_listener, o);
}

// Only the wl_output v4 name event is needed. Ignore mode, scale and geometry.
static int output_event(const void *data, void *proxy, uint32_t opcode,
                        const struct wl_message *msg, union wl_argument *args) {
    (void)data; (void)opcode;
    if (!strcmp(msg->name, "name")) {
        struct output *o = wl_proxy_get_user_data(proxy);
        if (strlen(args[0].s) < sizeof o->connector) {
            strcpy(o->connector, args[0].s);
            load_settings();  // also restore a hot-plugged output
            if (o->size) { apply(o); write_status(); }
        }
    }
    return 0;
}

static void global(void *data, struct wl_registry *reg, uint32_t name, const char *iface,
                   uint32_t version) {
    (void)data;
    if (!strcmp(iface, wl_output_interface.name)) {
        struct output *o = calloc(1, sizeof *o);
        o->brightness = 1;
        o->wl = wl_registry_bind(reg, name, &wl_output_interface, version >= 4 ? 4 : 1);
        wl_proxy_add_dispatcher((struct wl_proxy *)o->wl, output_event, NULL, o);
        o->name = name;
        o->next = outputs;
        outputs = o;
        take_control(o);
    } else if (!strcmp(iface, zwlr_gamma_control_manager_v1_interface.name)) {
        manager = wl_registry_bind(reg, name, &zwlr_gamma_control_manager_v1_interface, 1);
        for (struct output *o = outputs; o; o = o->next) take_control(o);
    }
}

static void global_remove(void *data, struct wl_registry *reg, uint32_t name) {
    (void)data; (void)reg;
    for (struct output **p = &outputs; *p; p = &(*p)->next) {
        struct output *o = *p;
        if (o->name != name) continue;
        if (o->ctl) zwlr_gamma_control_v1_destroy(o->ctl);
        if (wl_output_get_version(o->wl) >= WL_OUTPUT_RELEASE_SINCE_VERSION)
            wl_output_release(o->wl);
        else wl_output_destroy(o->wl);
        *p = o->next;
        free(o);
        write_status();
        return;
    }
}

static const struct wl_registry_listener registry_listener = {global, global_remove};

int main(void) {
    // Block signals first: the popup may send SIGUSR1 right after spawning us.
    sigset_t mask;
    sigemptyset(&mask);
    sigaddset(&mask, SIGUSR1);
    sigaddset(&mask, SIGTERM);
    sigaddset(&mask, SIGINT);
    sigprocmask(SIG_BLOCK, &mask, NULL);
    const char *home = getenv("HOME"), *run = getenv("XDG_RUNTIME_DIR");
    struct stat info;
    if (!run || *run != '/' || lstat(run, &info) < 0 || !S_ISDIR(info.st_mode) ||
        (info.st_mode & 07777) != 0700 || info.st_uid != getuid()) {
        fprintf(stderr, "gammad: XDG_RUNTIME_DIR must be an absolute path to a user-owned directory with mode 0700\n");
        return 1;
    }
    if (!home || *home != '/' ||
        snprintf(state_path, sizeof state_path, "%s/.config/swaybar/display-state", home) >= (int)sizeof state_path ||
        snprintf(status_path, sizeof status_path, "%s/swaybar-gammad.status", run) >= (int)sizeof status_path ||
        snprintf(gammastep_config, sizeof gammastep_config, "%s/.config/gammastep/config.ini", home) >= (int)sizeof gammastep_config) {
        fprintf(stderr, "gammad: missing or invalid configuration or runtime path\n");
        return 1;
    }
    load_settings();
    if (cur.autotemp) read_schedule();

    struct wl_display *dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "gammad: no wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &registry_listener, NULL);
    wl_display_roundtrip(dpy);
    if (!manager) { fprintf(stderr, "gammad: compositor lacks wlr-gamma-control\n"); return 1; }
    wl_display_roundtrip(dpy);

    int sfd = signalfd(-1, &mask, SFD_CLOEXEC);

    struct pollfd fds[2] = {{wl_display_get_fd(dpy), POLLIN, 0}, {sfd, POLLIN, 0}};
    for (;;) {
        while (wl_display_prepare_read(dpy) != 0) wl_display_dispatch_pending(dpy);
        wl_display_flush(dpy);
        // Following the schedule: recheck it every minute (smooth enough for dusk/dawn).
        int ready = poll(fds, 2, cur.autotemp ? 60000 : -1);
        if (ready < 0) {
            wl_display_cancel_read(dpy);
            if (errno == EINTR) continue;
            break;
        }
        if (ready == 0) {
            wl_display_cancel_read(dpy);
            read_schedule();
            for (struct output *o = outputs; o; o = o->next) apply(o);
            write_status();
            continue;
        }
        if (fds[0].revents & POLLIN) wl_display_read_events(dpy);
        else wl_display_cancel_read(dpy);
        if (fds[0].revents & (POLLERR | POLLHUP)) break;
        wl_display_dispatch_pending(dpy);

        if (fds[1].revents & POLLIN) {
            struct signalfd_siginfo si;
            if (read(sfd, &si, sizeof si) != sizeof si) continue;
            if (si.ssi_signo != SIGUSR1) break;
            load_settings();
            if (cur.autotemp) read_schedule();
            for (struct output *o = outputs; o; o = o->next) {
                // Retry outputs another gamma app held before.
                if (o->failed) { o->failed = 0; take_control(o); }
                else apply(o);
            }
            write_status();
        }
    }
    unlink(status_path);
    wl_display_disconnect(dpy);
    return 0;
}
