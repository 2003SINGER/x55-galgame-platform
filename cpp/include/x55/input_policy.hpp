// X55 Platform v1.1 common input policy — header-only C++17 reference.
//
// This file is the C++ counterpart of x55platform/input_core.py + viewport.py.
// It intentionally has no JSON dependency; a host reads the same resolved
// config fields (or a generated config header) and fills Config / Viewport.
// Both implementations are checked against spec/shared_vectors.json + .tsv.
//
// Scope: radial deadzone, magnitude ** 1.35, 600 screen px/s cap, dpad pointer,
// pointer buttons/keys/native emits, START guard, SELECT+START 0.6 s exit,
// L1 triple-chord cancellation, focus/connected/suspended release + neutral
// gate, cursor 3 s auto-hide.  Real OS input/launch code remains host-side.
#pragma once

#include <algorithm>
#include <cmath>
#include <cstdint>
#include <map>
#include <optional>
#include <set>
#include <string>
#include <utility>
#include <vector>

namespace x55::policy {

inline constexpr double kNeutralEps = 0.02;

struct Viewport {
    int screen_w = 1280;
    int screen_h = 720;
    int stage_w = 1280;
    int stage_h = 720;
    double scale = 1.0;
    double x = 0.0;
    double y = 0.0;
    double w = 1280.0;
    double h = 720.0;

    static Viewport fit_stage(int stage_w, int stage_h, int screen_w = 1280, int screen_h = 720) {
        Viewport vp;
        vp.screen_w = screen_w;
        vp.screen_h = screen_h;
        vp.stage_w = stage_w;
        vp.stage_h = stage_h;
        double s = std::min(static_cast<double>(screen_w) / stage_w,
                            static_cast<double>(screen_h) / stage_h);
        vp.scale = s;
        vp.w = stage_w * s;
        vp.h = stage_h * s;
        vp.x = (screen_w - vp.w) / 2.0;
        vp.y = (screen_h - vp.h) / 2.0;
        return vp;
    }

    double left() const { return x; }
    double right() const { return x + w - 1.0; }
    double top() const { return y; }
    double bottom() const { return y + h - 1.0; }

    bool contains_screen(double px, double py) const {
        return px >= left() && px <= right() && py >= top() && py <= bottom();
    }

    std::pair<double, double> clamp_screen(double px, double py) const {
        px = std::max(left(), std::min(right(), px));
        py = std::max(top(), std::min(bottom(), py));
        return {px, py};
    }

    bool screen_to_stage(double px, double py, double& out_x, double& out_y) const {
        if (!contains_screen(px, py)) return false;
        out_x = (px - x) / scale;
        out_y = (py - y) / scale;
        return true;
    }
};

enum class InputMode { InternalPointer, SystemPointer, Native };

struct Config {
    InputMode mode = InputMode::InternalPointer;
    bool dpad_pointer = false;
    bool exit_normal_enabled = true;
    double deadzone = 0.16;
    double curve_exponent = 1.35;
    double max_speed_px_s = 600.0;
    double dpad_speed_ratio = 0.75;
    double cursor_hide_ms = 3000.0;
    double exit_hold_ms = 600.0;
    std::vector<std::string> exit_chord{"select", "start"};
    std::vector<std::string> emergency_chord{"l1", "select", "start"};
    std::map<std::string, std::string> bindings;  // source -> emit
};

class EventSink {
public:
    virtual ~EventSink() = default;
    virtual void on_pointer_move(double x, double y) = 0;
    virtual void on_pointer_button(int button, bool down, double x, double y) = 0;
    virtual void on_key(int code, bool down) = 0;
    virtual void on_native(const std::string& action, bool down) = 0;
    virtual void on_exit_request(const std::string& reason) = 0;
    virtual void on_system_emergency(const std::vector<std::string>& buttons) = 0;
};

class InputCore {
public:
    InputCore(Config cfg, Viewport vp, EventSink* sink)
        : cfg_(std::move(cfg)), vp_(vp), sink_(sink) {
        pointer_x_ = static_cast<double>(vp_.screen_w) / 2.0;
        pointer_y_ = static_cast<double>(vp_.screen_h) / 2.0;
    }

    // -- read-only state ------------------------------------------------
    double pointer_x() const { return pointer_x_; }
    double pointer_y() const { return pointer_y_; }
    bool cursor_visible() const { return cursor_visible_; }
    bool blocked() const { return blocked_; }
    bool focused() const { return focused_; }
    bool connected() const { return connected_; }
    bool suspended() const { return suspended_; }
    int exit_request_count() const { return exit_request_count_; }
    double time_ms() const { return time_ms_; }
    const Viewport& viewport() const { return vp_; }
    bool active() const { return focused_ && connected_ && !suspended_ && !blocked_; }

    // -- physical input -------------------------------------------------
    void set_axis(const std::string& axis, double value) {
        if (axis == "lx") lx_ = std::max(-1.0, std::min(1.0, value));
        else if (axis == "ly") ly_ = std::max(-1.0, std::min(1.0, value));
    }

    void set_axes(double lx, double ly) {
        lx_ = std::max(-1.0, std::min(1.0, lx));
        ly_ = std::max(-1.0, std::min(1.0, ly));
    }

    void button_down(const std::string& source) {
        if (buttons_.count(source)) return;
        buttons_.insert(source);
        if (source == "select" || source == "l1") {
            on_chord_button_change();
            return;
        }
        if (source == "start") {
            if (active()) {
                start_pending_ = true;
                start_guarded_ = buttons_.count("select") || buttons_.count("l1");
            } else {
                start_pending_ = false;
            }
            on_chord_button_change();
            return;
        }
        if (!active()) return;
        if (buttons_.count("select") || buttons_.count("l1")) return;
        auto it = cfg_.bindings.find(source);
        if (it != cfg_.bindings.end()) {
            active_sources_.insert(source);
            active_actions_[source] = it->second;
            emit_down(it->second);
        }
    }

    void button_up(const std::string& source) {
        auto bit = buttons_.find(source);
        if (bit == buttons_.end()) return;
        buttons_.erase(bit);
        if (source == "start") {
            bool pending = start_pending_;
            bool guarded = start_guarded_;
            start_pending_ = false;
            start_guarded_ = false;
            if (pending && !guarded && !exit_fired_ && !exit_canceled_) {
                auto bind = cfg_.bindings.find("start");
                if (bind != cfg_.bindings.end()) {
                    emit_down(bind->second);
                    emit_up(bind->second);
                }
            }
            on_chord_button_change();
            return;
        }
        if (source == "select" || source == "l1") {
            on_chord_button_change();
            return;
        }
        auto ait = active_sources_.find(source);
        if (ait != active_sources_.end()) {
            std::string emit;
            auto a = active_actions_.find(source);
            if (a != active_actions_.end()) {
                emit = a->second;
                active_actions_.erase(a);
            }
            active_sources_.erase(ait);
            if (!emit.empty()) emit_up(emit);
        }
        on_chord_button_change();
    }

    void set_focus(bool focused) {
        if (focused == focused_) return;
        focused_ = focused;
        if (!focused) {
            release_all();
            blocked_ = true;
        } else {
            blocked_ = !is_neutral();
        }
    }

    void set_connected(bool connected) {
        if (connected == connected_) return;
        connected_ = connected;
        if (!connected) {
            release_all();
            blocked_ = true;
        } else {
            blocked_ = !is_neutral();
        }
    }

    void set_suspended(bool suspended) {
        if (suspended == suspended_) return;
        suspended_ = suspended;
        if (suspended) {
            release_all();
            blocked_ = true;
        } else {
            blocked_ = !is_neutral();
        }
    }

    void set_viewport(const Viewport& vp) {
        vp_ = vp;
        if (cfg_.mode == InputMode::Native) return;
        clamp_pointer();
        cursor_visible_ = true;
        last_cursor_activity_ms_ = time_ms_;
        sink_->on_pointer_move(pointer_x_, pointer_y_);
    }

    // -- time / pointer -------------------------------------------------
    void advance(double dt_ms) {
        if (dt_ms < 0) return;
        time_ms_ += dt_ms;
        if (blocked_ && is_neutral()) blocked_ = false;

        bool moved = false;
        if (active() && cfg_.mode != InputMode::Native) {
            auto [vx, vy] = pointer_vector();
            if (vx != 0.0 || vy != 0.0) {
                double dx = vx * cfg_.max_speed_px_s * (dt_ms / 1000.0);
                double dy = vy * cfg_.max_speed_px_s * (dt_ms / 1000.0);
                double old_x = pointer_x_;
                double old_y = pointer_y_;
                pointer_x_ += dx;
                pointer_y_ += dy;
                clamp_pointer();
                if (pointer_x_ != old_x || pointer_y_ != old_y) {
                    moved = true;
                    cursor_visible_ = true;
                    last_cursor_activity_ms_ = time_ms_;
                    sink_->on_pointer_move(pointer_x_, pointer_y_);
                }
            }
        }
        tick_exit_chord();
        if (cfg_.mode != InputMode::Native && cursor_visible_ &&
            (time_ms_ - last_cursor_activity_ms_) >= cfg_.cursor_hide_ms) {
            cursor_visible_ = false;
        }
        (void)moved;
    }

private:
    Config cfg_;
    Viewport vp_;
    EventSink* sink_;

    double pointer_x_ = 640.0;
    double pointer_y_ = 360.0;
    bool cursor_visible_ = false;
    double last_cursor_activity_ms_ = 0.0;

    double lx_ = 0.0;
    double ly_ = 0.0;
    std::set<std::string> buttons_;

    bool focused_ = true;
    bool connected_ = true;
    bool suspended_ = false;
    bool blocked_ = false;

    std::map<std::string, int> emit_refs_;
    std::set<std::string> active_sources_;
    std::map<std::string, std::string> active_actions_;

    double time_ms_ = 0.0;
    std::optional<double> chord_started_at_;
    bool exit_fired_ = false;
    bool exit_canceled_ = false;
    bool emergency_seen_ = false;
    bool start_pending_ = false;
    bool start_guarded_ = false;
    int exit_request_count_ = 0;

    bool is_neutral() const {
        return buttons_.empty() && std::abs(lx_) < kNeutralEps && std::abs(ly_) < kNeutralEps;
    }

    bool has_all(const std::vector<std::string>& names) const {
        for (const auto& n : names) {
            if (!buttons_.count(n)) return false;
        }
        return true;
    }

    bool has_any(const std::vector<std::string>& names) const {
        for (const auto& n : names) {
            if (buttons_.count(n)) return true;
        }
        return false;
    }

    std::pair<double, double> pointer_vector() const {
        double mag = std::hypot(lx_, ly_);
        double vx = 0.0, vy = 0.0;
        if (mag >= cfg_.deadzone && mag > 0.0) {
            double norm = std::min(1.0, (mag - cfg_.deadzone) / (1.0 - cfg_.deadzone));
            double strength = std::pow(norm, cfg_.curve_exponent);
            vx += (lx_ / mag) * strength;
            vy += (ly_ / mag) * strength;
        }
        if (cfg_.dpad_pointer && cfg_.mode != InputMode::Native) {
            double dx = (buttons_.count("dpad_right") ? 1.0 : 0.0) -
                        (buttons_.count("dpad_left") ? 1.0 : 0.0);
            double dy = (buttons_.count("dpad_down") ? 1.0 : 0.0) -
                        (buttons_.count("dpad_up") ? 1.0 : 0.0);
            if (dx != 0.0 || dy != 0.0) {
                double dm = std::hypot(dx, dy);
                vx += (dx / dm) * cfg_.dpad_speed_ratio;
                vy += (dy / dm) * cfg_.dpad_speed_ratio;
            }
        }
        double vm = std::hypot(vx, vy);
        if (vm > 1.0) {
            vx /= vm;
            vy /= vm;
        }
        return {vx, vy};
    }

    void clamp_pointer() {
        auto p = vp_.clamp_screen(pointer_x_, pointer_y_);
        pointer_x_ = p.first;
        pointer_y_ = p.second;
    }

    void emit_down(const std::string& emit) {
        int& ref = emit_refs_[emit];
        if (ref > 0) {
            ++ref;
            return;
        }
        ++ref;
        if (emit == "pointer_left") {
            cursor_visible_ = true;
            last_cursor_activity_ms_ = time_ms_;
            sink_->on_pointer_button(0, true, pointer_x_, pointer_y_);
        } else if (emit == "pointer_right") {
            cursor_visible_ = true;
            last_cursor_activity_ms_ = time_ms_;
            sink_->on_pointer_button(1, true, pointer_x_, pointer_y_);
        } else if (emit.rfind("key:", 0) == 0) {
            int code = static_cast<int>(std::stol(emit.substr(4), nullptr, 16));
            sink_->on_key(code, true);
        } else if (emit.rfind("native:", 0) == 0) {
            sink_->on_native(emit.substr(7), true);
        }
    }

    void emit_up(const std::string& emit) {
        auto it = emit_refs_.find(emit);
        if (it == emit_refs_.end()) return;
        if (it->second > 1) {
            --it->second;
            return;
        }
        emit_refs_.erase(it);
        if (emit == "pointer_left") {
            sink_->on_pointer_button(0, false, pointer_x_, pointer_y_);
        } else if (emit == "pointer_right") {
            sink_->on_pointer_button(1, false, pointer_x_, pointer_y_);
        } else if (emit.rfind("key:", 0) == 0) {
            int code = static_cast<int>(std::stol(emit.substr(4), nullptr, 16));
            sink_->on_key(code, false);
        } else if (emit.rfind("native:", 0) == 0) {
            sink_->on_native(emit.substr(7), false);
        }
    }

    void reset_exit_state() {
        chord_started_at_.reset();
        exit_fired_ = false;
        exit_canceled_ = false;
        emergency_seen_ = false;
        start_guarded_ = false;
    }

    void release_all() {
        for (const auto& kv : emit_refs_) {
            const std::string& emit = kv.first;
            if (emit == "pointer_left") {
                sink_->on_pointer_button(0, false, pointer_x_, pointer_y_);
            } else if (emit == "pointer_right") {
                sink_->on_pointer_button(1, false, pointer_x_, pointer_y_);
            } else if (emit.rfind("key:", 0) == 0) {
                int code = static_cast<int>(std::stol(emit.substr(4), nullptr, 16));
                sink_->on_key(code, false);
            } else if (emit.rfind("native:", 0) == 0) {
                sink_->on_native(emit.substr(7), false);
            }
        }
        emit_refs_.clear();
        active_sources_.clear();
        active_actions_.clear();
        start_pending_ = false;
        start_guarded_ = false;
        reset_exit_state();
        cursor_visible_ = false;
    }

    void on_chord_button_change() {
        bool chord_down = has_all(cfg_.exit_chord);
        bool emergency_down = has_all(cfg_.emergency_chord);

        if (buttons_.count("l1") && start_pending_) start_guarded_ = true;

        if (emergency_down && active()) {
            if (!emergency_seen_) {
                emergency_seen_ = true;
                exit_canceled_ = true;
                exit_fired_ = false;
                sink_->on_system_emergency(cfg_.emergency_chord);
            }
            return;
        }
        if (chord_down && active()) {
            if (exit_canceled_) return;
            if (!chord_started_at_.has_value()) chord_started_at_ = time_ms_;
        } else {
            chord_started_at_.reset();
            exit_fired_ = false;
            if (!chord_down && !has_any(cfg_.exit_chord)) {
                exit_canceled_ = false;
                emergency_seen_ = false;
            }
        }
        if (buttons_.count("start") && start_pending_) {
            if (buttons_.count("select") || buttons_.count("l1")) start_guarded_ = true;
        }
    }

    void tick_exit_chord() {
        if (!active() || !cfg_.exit_normal_enabled) return;
        if (!has_all(cfg_.exit_chord) || exit_canceled_ || exit_fired_) return;
        if (!chord_started_at_.has_value()) return;
        if (time_ms_ - *chord_started_at_ + 1e-6 >= cfg_.exit_hold_ms) {
            exit_fired_ = true;
            ++exit_request_count_;
            sink_->on_exit_request("normal_chord");
        }
    }
};

}  // namespace x55::policy
