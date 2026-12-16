// Holds a gamma ramp on every output (wlr-gamma-control) so the display
// popup can adjust contrast, gamma, colour temperature, dimming and invert.
// Settings come from ~/.config/swaybar/display-state (key=value lines);
// SIGUSR1 rereads them. Killing the daemon restores normal colours.
#define _GNU_SOURCE
#include <errno.h>
#include <math.h>
#include <glob.h>
#include <time.h>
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
    int day, night;
};

// gammastep schedule, from `gammastep -p` (print mode, never touches the screen).
struct schedule {
    int ok, day, night;
    double temperature, brightness;
    char period[64];
};

struct output {
    struct wl_output *wl;
    struct zwlr_gamma_control_v1 *ctl;
    uint32_t name;
    char connector[64];
    double brightness;   // per-output multiplier, independent of picture presets
    int follow_backlight;
    struct settings settings;
    struct schedule schedule;
    uint32_t size;
    int failed;
    struct output *next;
};

static struct zwlr_gamma_control_manager_v1 *manager;
static struct output *outputs;
static int reload = 1;
static char state_path[512], status_path[512], gammastep_config[512];

static double clamp(double v, double lo, double hi) { return v < lo ? lo : v > hi ? hi : v; }

static int internal(const char *name) {
    return !strncmp(name, "eDP-", 4) || !strncmp(name, "LVDS-", 5) || !strncmp(name, "DSI-", 4);
}

static int panel_value(const char *panel, const char *property) {
    char path[512];
    if (snprintf(path, sizeof path, "%s/%s", panel, property) >= (int)sizeof path) return -1;
    FILE *f = fopen(path, "r");
    if (!f) return -1;
    int value;
    if (fscanf(f, "%d", &value) != 1) value = -1;
    fclose(f);
    return value;
}

// Match brightness.py, including changes from brightness keys outside the bar.
static double backlight(void) {
    glob_t paths = {0};
    double value = 100;
    if (glob("/sys/class/backlight/*", 0, NULL, &paths) == 0) {
        int current = panel_value(paths.gl_pathv[0], "brightness");
        int max = panel_value(paths.gl_pathv[0], "max_brightness");
        if (current >= 0 && max > 0) value = nearbyint(100.0 * current / max);
    }
    globfree(&paths);
    return clamp(value, 10, 100) / 100;
}

static void set_value(struct settings *s, const char *key, double val) {
    if (!strcmp(key, "contrast")) s->contrast = clamp(val, 0.5, 1.5);
    else if (!strcmp(key, "gamma")) s->gamma = clamp(val, 0.5, 2.0);
    else if (!strcmp(key, "temperature")) s->temperature = clamp(val, 1500, 6500);
    else if (!strcmp(key, "dim")) s->dim = clamp(val, 0.3, 1.0);
    else if (!strcmp(key, "invert")) s->invert = val != 0;
    else if (!strcmp(key, "auto")) s->autotemp = val != 0;
    else if (!strcmp(key, "temp-day")) s->day = clamp(val, 1500, 6500);
    else if (!strcmp(key, "temp-night")) s->night = clamp(val, 1500, 6500);
}

// An output may override just one endpoint of the shared gammastep schedule.
static void read_temperatures(struct settings *s) {
    FILE *f = fopen(gammastep_config, "r");
    if (!f) return;
    char line[256], key[96];
    int general = 0;
    double val;
    while (fgets(line, sizeof line, f)) {
        if (sscanf(line, " [%95[^]]", key) == 1) general = !strcmp(key, "general");
        else if (general && sscanf(line, " %95[^= \t] = %lf", key, &val) == 2 && isfinite(val)) {
            if (!strcmp(key, "temp-day") || !strcmp(key, "temp-night")) set_value(s, key, val);
        }
    }
    fclose(f);
}

static void load_settings(void) {
    struct settings base = {1, 1, 6500, 1, 0, 0, 6500, 4500};
    read_temperatures(&base);
    char line[256], key[96], main[64] = "";
    double val, main_level = 1;
    FILE *f = fopen(state_path, "r");
    // Two passes over the same snapshot so key order never affects inheritance.
    while (f && fgets(line, sizeof line, f)) {
        if (sscanf(line, " %95[^=]=%lf", key, &val) != 2 || !isfinite(val)) continue;
        if (!strncmp(key, "main.", 5) && strlen(key + 5) < sizeof main) strcpy(main, key + 5);
        else set_value(&base, key, val);
    }
    for (struct output *o = outputs; o; o = o->next) {
        o->settings = base;
        o->brightness = 0; // unset
        o->follow_backlight = 0;
    }
    if (f) rewind(f);
    while (f && fgets(line, sizeof line, f)) {
        if (sscanf(line, " %95[^=]=%lf", key, &val) != 2 || !isfinite(val)) continue;
        char *connector = strchr(key, '.');
        if (!connector) continue;
        *connector++ = 0;
        if (!strcmp(key, "brightness") && !strcmp(connector, main))
            main_level = clamp(val, 10, 100) / 100;
        for (struct output *o = outputs; o; o = o->next) {
            if (!*o->connector || strcmp(connector, o->connector)) continue;
            if (!strcmp(key, "brightness")) o->brightness = clamp(val, 10, 100) / 100;
            else set_value(&o->settings, key, val);
        }
    }
    if (f) fclose(f);
    for (struct output *o = outputs; o; o = o->next) {
        // The laptop already applies brightness in hardware. Never dim it twice.
        if (!*o->connector || internal(o->connector)) o->brightness = 1;
        else if (!o->brightness) {
            o->follow_backlight = !*main;
            o->brightness = *main ? main_level : backlight();
        }
    }
}

// Ask gammastep what its config.ini schedule wants right now.
static void read_schedule(struct output *o) {
    struct schedule *sched = &o->schedule;
    *sched = (struct schedule){.day = o->settings.day, .night = o->settings.night};
    char temps[32];
    snprintf(temps, sizeof temps, "%d:%d", o->settings.day, o->settings.night);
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
        execlp("timeout", "timeout", "5", "gammastep", "-p", "-c", gammastep_config,
               "-t", temps, (char *)NULL);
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
    if (!WIFEXITED(status) || WEXITSTATUS(status) != 0 ||
        !isfinite(temp) || !isfinite(bright) || temp <= 0) return;
    sched->ok = 1;
    sched->temperature = clamp(temp, 1500, 6500);
    sched->brightness = clamp(bright, 0.3, 1.0);
    snprintf(sched->period, sizeof sched->period, "%s", period);
}

// Query once per distinct pair of temperatures, even with several followers.
static void read_schedules(int force) {
    for (struct output *o = outputs; o; o = o->next) {
        if (!o->settings.autotemp) continue;
        struct output *p = outputs;
        while (p != o && (!p->settings.autotemp || p->settings.day != o->settings.day ||
                          p->settings.night != o->settings.night)) p = p->next;
        if (p != o) o->schedule = p->schedule;
        else if (force || !o->schedule.ok || o->schedule.day != o->settings.day ||
                 o->schedule.night != o->settings.night) read_schedule(o);
    }
}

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
    for (struct output *o = outputs; o; o = o->next) {
        const char *name = o->connector;
        if (!*name) continue;
        fprintf(f, "failed.%s=%d\n", name, o->failed);
        if (o->size && !o->failed)
            fprintf(f, "brightness.%s=%.0f\n", name, o->brightness * 100);
        if (o->settings.autotemp)
            fprintf(f, "schedule.%s=%s\nperiod.%s=%s\ntemp.%s=%.0f\n",
                    name, o->schedule.ok ? "ok" : "error", name, o->schedule.period,
                    name, o->schedule.temperature);
    }
    fclose(f);
}

static void fill_ramp(const struct output *o, uint16_t *t, size_t n) {
    const struct settings cur = o->settings;
    int scheduled = cur.autotemp && o->schedule.ok;
    double wp[3];
    white_point(scheduled ? o->schedule.temperature : cur.temperature, wp);
    double dim = o->brightness * cur.dim * (scheduled ? o->schedule.brightness : 1);
    for (size_t i = 0; i < n; i++) {
        double v = n > 1 ? (double)i / (n - 1) : 0;
        if (cur.invert) v = 1 - v;
        v = clamp((v - 0.5) * cur.contrast + 0.5, 0, 1);
        v = pow(v, 1.0 / cur.gamma) * dim;
        for (int c = 0; c < 3; c++)
            t[c * n + i] = (uint16_t)(clamp(v * wp[c], 0, 1) * 65535 + 0.5);
    }
}

static void apply(struct output *o) {
    if (!o->ctl || !o->size || o->failed) return;
    size_t n = o->size, bytes = n * 3 * sizeof(uint16_t);
    int fd = memfd_create("gamma", MFD_CLOEXEC);
    if (fd < 0 || ftruncate(fd, bytes) < 0) { if (fd >= 0) close(fd); return; }
    uint16_t *t = mmap(NULL, bytes, PROT_READ | PROT_WRITE, MAP_SHARED, fd, 0);
    if (t == MAP_FAILED) { close(fd); return; }
    fill_ramp(o, t, n);
    munmap(t, bytes);
    zwlr_gamma_control_v1_set_gamma(o->ctl, fd);
    close(fd);
}

static void gamma_size(void *data, struct zwlr_gamma_control_v1 *ctl, uint32_t size) {
    (void)ctl;
    struct output *o = data;
    o->size = size;
    if (reload) return;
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
            reload = 1;  // resolve all newly announced outputs together
        }
    }
    return 0;
}

static void global(void *data, struct wl_registry *reg, uint32_t name, const char *iface,
                   uint32_t version) {
    (void)data;
    if (!strcmp(iface, wl_output_interface.name)) {
        struct output *o = calloc(1, sizeof *o);
        reload = 1;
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

    struct wl_display *dpy = wl_display_connect(NULL);
    if (!dpy) { fprintf(stderr, "gammad: no wayland display\n"); return 1; }
    struct wl_registry *reg = wl_display_get_registry(dpy);
    wl_registry_add_listener(reg, &registry_listener, NULL);
    wl_display_roundtrip(dpy);
    if (!manager) { fprintf(stderr, "gammad: compositor lacks wlr-gamma-control\n"); return 1; }
    wl_display_roundtrip(dpy);

    int sfd = signalfd(-1, &mask, SFD_CLOEXEC);

    struct pollfd fds[2] = {{wl_display_get_fd(dpy), POLLIN, 0}, {sfd, POLLIN, 0}};
    time_t next_schedule = time(NULL) + 60;
    for (;;) {
        while (wl_display_prepare_read(dpy) != 0) wl_display_dispatch_pending(dpy);
        // Coalesce hotplug events. Reuse the schedule during unrelated slider changes.
        time_t now = time(NULL);
        if (reload || now >= next_schedule) {
            load_settings();
            read_schedules(now >= next_schedule);
            if (now >= next_schedule) next_schedule = now + 60;
            for (struct output *o = outputs; o; o = o->next) apply(o);
            write_status();
            reload = 0;
        }
        wl_display_flush(dpy);
        int follow = 0, automatic = 0;
        for (struct output *o = outputs; o; o = o->next) {
            follow |= o->follow_backlight;
            automatic |= o->settings.autotemp;
        }
        int timeout = automatic ? (int)clamp(next_schedule - now, 0, 60) * 1000 : -1;
        int ready = poll(fds, 2, follow ? 500 : timeout);
        if (ready < 0) {
            wl_display_cancel_read(dpy);
            if (errno == EINTR) continue;
            break;
        }
        if (fds[0].revents & POLLIN) wl_display_read_events(dpy);
        else wl_display_cancel_read(dpy);
        if (fds[0].revents & (POLLERR | POLLHUP)) break;
        wl_display_dispatch_pending(dpy);

        if (fds[1].revents & POLLIN) {
            struct signalfd_siginfo si;
            if (read(sfd, &si, sizeof si) != sizeof si) continue;
            if (si.ssi_signo != SIGUSR1) break;
            reload = 1;
            // Retry outputs another gamma app held before.
            for (struct output *o = outputs; o; o = o->next) {
                if (o->failed) { o->failed = 0; take_control(o); }
            }
        } else if (follow && !ready) {
            double level = backlight();
            int changed = 0;
            for (struct output *o = outputs; o; o = o->next) {
                if (!o->follow_backlight || o->brightness == level) continue;
                o->brightness = level;
                apply(o);
                changed = 1;
            }
            if (changed) write_status();
        }
    }
    unlink(status_path);
    wl_display_disconnect(dpy);
    return 0;
}
