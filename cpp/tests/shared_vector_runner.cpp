// Shared-vector runner for cpp/include/x55/input_policy.hpp.
// Reads spec/shared_vectors.tsv (generated from the Python reference) and
// prints one summary block per CASE.  Python compares the numbers to
// spec/shared_vectors.json; no test expectations live only in C++.
#include <cmath>
#include <cstdint>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <map>
#include <set>
#include <sstream>
#include <string>
#include <vector>

#include "x55/input_policy.hpp"

using namespace x55::policy;

struct Counters : EventSink {
    int pointer_moves = 0;
    int down0 = 0, up0 = 0, down1 = 0, up1 = 0;
    int key_down = 0, key_up = 0;
    int native_down = 0, native_up = 0, native_events = 0;
    int exit_requests = 0;
    int system_emergency = 0;

    void on_pointer_move(double, double) override { ++pointer_moves; }
    void on_pointer_button(int button, bool down, double, double) override {
        if (button == 0) { if (down) ++down0; else ++up0; }
        else if (button == 1) { if (down) ++down1; else ++up1; }
    }
    void on_key(int, bool down) override { if (down) ++key_down; else ++key_up; }
    void on_native(const std::string&, bool down) override {
        ++native_events;
        if (down) ++native_down; else ++native_up;
    }
    void on_exit_request(const std::string&) override { ++exit_requests; }
    void on_system_emergency(const std::vector<std::string>&) override { ++system_emergency; }
};

struct Event {
    std::string kind;
    double t = 0.0;
    double a = 0.0, b = 0.0;
    std::string source;
    int down = 0;
    int w = 0, h = 0, sw = 0, sh = 0;
};

struct CaseSpec {
    std::string name;
    Config cfg;
    double hz = 60.0;
    double duration = 0.0;
    int stage_w = 1280, stage_h = 720;
    int screen_w = 1280, screen_h = 720;
    std::vector<Event> events;
};

static long long key_of(double t) { return static_cast<long long>(std::llround(t * 1e9)); }

static std::vector<std::string> tokens(const std::string& line) {
    std::istringstream iss(line);
    std::vector<std::string> out;
    std::string t;
    while (iss >> t) out.push_back(t);
    return out;
}

static void print_value(const std::string& k, double v) {
    std::cout << k << "=" << std::setprecision(15) << v << "\n";
}

static void run_case(CaseSpec& spec) {
    Viewport vp = Viewport::fit_stage(spec.stage_w, spec.stage_h, spec.screen_w, spec.screen_h);
    Counters sink;
    InputCore core(spec.cfg, vp, &sink);
    const double initial_x = core.pointer_x();
    const double initial_y = core.pointer_y();

    double dt = 1000.0 / spec.hz;
    int n_ticks = static_cast<int>(spec.duration / dt + 1e-9);
    std::set<long long> keys;
    std::map<long long, std::vector<const Event*>> by_key;
    keys.insert(key_of(0.0));
    keys.insert(key_of(spec.duration));
    for (int i = 1; i <= n_ticks; ++i) keys.insert(key_of(i * dt));
    for (const auto& ev : spec.events) {
        long long k = key_of(ev.t);
        keys.insert(k);
        by_key[k].push_back(&ev);
    }

    double cur = 0.0;
    for (long long k : keys) {
        double t = static_cast<double>(k) / 1e9;
        if (t > cur) {
            core.advance(t - cur);
            cur = t;
        }
        auto it = by_key.find(k);
        if (it == by_key.end()) continue;
        for (const Event* ev : it->second) {
            if (ev->kind == "axis") {
                core.set_axes(ev->a, ev->b);
            } else if (ev->kind == "button") {
                if (ev->down) core.button_down(ev->source);
                else core.button_up(ev->source);
            } else if (ev->kind == "focus") {
                core.set_focus(ev->down != 0);
            } else if (ev->kind == "connected") {
                core.set_connected(ev->down != 0);
            } else if (ev->kind == "suspended") {
                core.set_suspended(ev->down != 0);
            } else if (ev->kind == "stage_at") {
                core.set_viewport(Viewport::fit_stage(ev->w, ev->h, ev->sw, ev->sh));
            }
        }
    }

    double dx = core.pointer_x() - initial_x;
    double dy = core.pointer_y() - initial_y;
    double dist = std::hypot(dx, dy);
    std::cout << "CASE " << spec.name << "\n";
    print_value("distance_screen", dist);
    print_value("final_screen_x", core.pointer_x());
    print_value("final_screen_y", core.pointer_y());
    print_value("cursor_visible", core.cursor_visible() ? 1 : 0);
    print_value("blocked", core.blocked() ? 1 : 0);
    print_value("exit_requests", sink.exit_requests);
    print_value("exit_request_count", core.exit_request_count());
    print_value("system_emergency", sink.system_emergency);
    print_value("pointer_moves", sink.pointer_moves);
    print_value("pointer_down_0", sink.down0);
    print_value("pointer_up_0", sink.up0);
    print_value("pointer_down_1", sink.down1);
    print_value("pointer_up_1", sink.up1);
    print_value("key_down", sink.key_down);
    print_value("key_up", sink.key_up);
    print_value("native_down", sink.native_down);
    print_value("native_up", sink.native_up);
    print_value("native_events", sink.native_events);
    std::cout << "END\n";
}

int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "usage: shared_vector_runner <shared_vectors.tsv>\n";
        return 2;
    }
    std::ifstream in(argv[1]);
    if (!in) {
        std::cerr << "cannot open " << argv[1] << "\n";
        return 2;
    }
    bool have_case = false;
    CaseSpec spec;
    std::string line;
    while (std::getline(in, line)) {
        // strip CR for Windows files
        if (!line.empty() && line.back() == '\r') line.pop_back();
        if (line.empty() || line[0] == '#') continue;
        auto tok = tokens(line);
        if (tok.empty()) continue;
        const std::string& cmd = tok[0];
        if (cmd == "CASE") {
            spec = CaseSpec();
            spec.name = tok.size() > 1 ? tok[1] : "unnamed";
            have_case = true;
        } else if (!have_case) {
            continue;
        } else if (cmd == "END") {
            run_case(spec);
            have_case = false;
        } else if (cmd == "MODE") {
            spec.cfg.mode = tok[1] == "native" ? InputMode::Native
                            : tok[1] == "system_pointer" ? InputMode::SystemPointer
                            : InputMode::InternalPointer;
        } else if (cmd == "DPAD") {
            spec.cfg.dpad_pointer = tok[1] == "pointer";
        } else if (cmd == "CURSOR_HOST") {
            // cursor ownership is represented by the expected summary only;
            // C++ Core does not draw the host cursor.
            (void)tok;
        } else if (cmd == "EXIT_NORMAL") {
            spec.cfg.exit_normal_enabled = std::stoi(tok[1]) != 0;
        } else if (cmd == "DEADZONE") {
            spec.cfg.deadzone = std::stod(tok[1]);
        } else if (cmd == "EXPONENT") {
            spec.cfg.curve_exponent = std::stod(tok[1]);
        } else if (cmd == "MAX_SPEED") {
            spec.cfg.max_speed_px_s = std::stod(tok[1]);
        } else if (cmd == "DPAD_RATIO") {
            spec.cfg.dpad_speed_ratio = std::stod(tok[1]);
        } else if (cmd == "HIDE_MS") {
            spec.cfg.cursor_hide_ms = std::stod(tok[1]);
        } else if (cmd == "HOLD_MS") {
            spec.cfg.exit_hold_ms = std::stod(tok[1]);
        } else if (cmd == "SCREEN") {
            spec.screen_w = std::stoi(tok[1]);
            spec.screen_h = std::stoi(tok[2]);
        } else if (cmd == "STAGE") {
            spec.stage_w = std::stoi(tok[1]);
            spec.stage_h = std::stoi(tok[2]);
        } else if (cmd == "BIND") {
            spec.cfg.bindings[tok[1]] = tok[2];
        } else if (cmd == "HZ") {
            spec.hz = std::stod(tok[1]);
        } else if (cmd == "DURATION") {
            spec.duration = std::stod(tok[1]);
        } else if (cmd == "AXIS") {
            Event ev; ev.kind = "axis"; ev.t = std::stod(tok[1]); ev.a = std::stod(tok[2]); ev.b = std::stod(tok[3]);
            spec.events.push_back(ev);
        } else if (cmd == "BUTTON") {
            Event ev; ev.kind = "button"; ev.t = std::stod(tok[1]); ev.source = tok[2]; ev.down = std::stoi(tok[3]);
            spec.events.push_back(ev);
        } else if (cmd == "FOCUS" || cmd == "CONNECTED" || cmd == "SUSPENDED") {
            Event ev; ev.kind = cmd == "FOCUS" ? "focus" : cmd == "CONNECTED" ? "connected" : "suspended";
            ev.t = std::stod(tok[1]); ev.down = std::stoi(tok[2]);
            spec.events.push_back(ev);
        } else if (cmd == "STAGE_AT") {
            Event ev; ev.kind = "stage_at"; ev.t = std::stod(tok[1]); ev.w = std::stoi(tok[2]); ev.h = std::stoi(tok[3]);
            ev.sw = std::stoi(tok[4]); ev.sh = std::stoi(tok[5]);
            spec.events.push_back(ev);
        }
        // Unknown commands are ignored so the TSV can carry documentation,
        // but both runner and generator share the grammar above.
    }
    return 0;
}
