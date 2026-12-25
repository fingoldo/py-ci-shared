"""Unit tests for the shared Dart source scanners. In-memory sources with a fake reader, same
no-mocking-of-logic convention as this package's other tests (the reader is a dict lookup, not a
mock of the rule under test).
"""

from __future__ import annotations

from py_ci_shared.dart_scanners import (
    scan_hardcoded_ui_strings,
    scan_non_directional_layout,
    scan_painter_animation,
    scan_parse_serialize_catch,
    scan_provider_state_hygiene,
    scan_repaint_isolation,
    scan_tappable_semantics,
)


def _reader(sources: dict):
    return list(sources), (lambda rel: sources[rel])


class TestPainterAnimation:
    def test_should_repaint_true_is_flagged(self):
        files, read = _reader({"lib/p.dart": "bool shouldRepaint(covariant X old) => true;"})
        assert len(scan_painter_animation(files, read)) == 1

    def test_discriminating_should_repaint_passes(self):
        files, read = _reader({"lib/p.dart": "bool shouldRepaint(covariant X old) => old.value != value;"})
        assert scan_painter_animation(files, read) == {}

    def test_paint_allocated_in_a_loop_is_flagged(self):
        src = (
            "void paint(Canvas canvas, Size size) {\n"
            "  for (var i = 0; i < 10; i++) {\n"
            "    canvas.drawCircle(Offset.zero, 2, Paint()..color = c);\n"
            "  }\n"
            "}\n"
        )
        files, read = _reader({"lib/p.dart": src})
        problems = scan_painter_animation(files, read)
        assert len(problems) == 1
        assert "inside a loop" in next(iter(problems.values()))

    def test_paint_hoisted_out_of_the_loop_passes(self):
        src = (
            "void paint(Canvas canvas, Size size) {\n"
            "  final p = Paint();\n"
            "  for (var i = 0; i < 10; i++) {\n"
            "    canvas.drawCircle(Offset.zero, 2, p);\n"
            "  }\n"
            "}\n"
        )
        files, read = _reader({"lib/p.dart": src})
        assert scan_painter_animation(files, read) == {}

    def test_platform_dispatcher_motion_source_is_flagged(self):
        files, read = _reader({"lib/a.dart": "final r = WidgetsBinding.instance.platformDispatcher.accessibilityFeatures.disableAnimations;"})
        assert len(scan_painter_animation(files, read)) == 1

    def test_activate_intent_without_button_variant_is_flagged(self):
        files, read = _reader({"lib/a.dart": "CallbackAction<ActivateIntent>(onInvoke: (_) => x());"})
        problems = scan_painter_animation(files, read)
        assert len(problems) == 1
        assert "ButtonActivateIntent" in next(iter(problems.values()))

    def test_both_intents_handled_passes(self):
        src = "ActivateIntent: a, ButtonActivateIntent: b,"
        files, read = _reader({"lib/a.dart": src})
        assert scan_painter_animation(files, read) == {}

    def test_comment_mentioning_should_repaint_true_is_ignored(self):
        files, read = _reader({"lib/p.dart": "// bool shouldRepaint(X old) => true;\n"})
        assert scan_painter_animation(files, read) == {}


_WIDGET = "Widget build(BuildContext context) { return x; }"


class TestRepaintIsolation:
    def test_repeating_animation_without_boundary_is_flagged(self):
        files, read = _reader({"lib/a.dart": f"_controller.repeat();\n{_WIDGET}"})
        assert len(scan_repaint_isolation(files, read)) == 1

    def test_repeating_animation_with_boundary_passes(self):
        files, read = _reader({"lib/a.dart": f"_controller.repeat();\nRepaintBoundary(child: x);\n{_WIDGET}"})
        assert scan_repaint_isolation(files, read) == {}

    def test_utility_that_repeats_a_callers_controller_is_not_flagged(self):
        # No build() and no painter: there is no subtree here to isolate, so demanding a
        # RepaintBoundary would be asking for a widget the file does not have.
        files, read = _reader({"lib/reduced_motion.dart": "static void syncRepeat(BuildContext c, AnimationController x) { x.repeat(); }"})
        assert scan_repaint_isolation(files, read) == {}

    def test_animated_builder_rebuilding_an_image_without_child_is_flagged(self):
        src = "RepaintBoundary(child: AnimatedBuilder(animation: a, builder: (c, _) => Image.asset('x.png')));"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_repaint_isolation(files, read)
        assert len(problems) == 1
        assert "child:" in next(iter(problems.values()))

    def test_animated_builder_with_child_slot_passes(self):
        src = "RepaintBoundary(child: AnimatedBuilder(animation: a, child: Image.asset('x.png'), builder: (c, ch) => ch!));"
        files, read = _reader({"lib/a.dart": src})
        assert scan_repaint_isolation(files, read) == {}


class TestHardcodedStrings:
    def test_enum_display_string_is_flagged(self):
        files, read = _reader({"lib/e.dart": "enum Design { aiSlop('AI Slop', 'Excessive gradients'), wave('Wave', 'Curves') }"})
        problems = scan_hardcoded_ui_strings(files, read)
        assert len(problems) == 1
        assert "AI Slop" in next(iter(problems.values()))

    def test_bare_enum_passes(self):
        files, read = _reader({"lib/e.dart": "enum Design { aiSlop, wave }"})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_literal_text_widget_is_flagged(self):
        files, read = _reader({"lib/a.dart": "const Text('Cancel this order'),"})
        assert len(scan_hardcoded_ui_strings(files, read)) == 1

    def test_literal_in_a_log_call_is_ignored(self):
        files, read = _reader({"lib/a.dart": "AppLog.log('Started the sync engine', tag: 'x');"})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_capitalised_fallback_is_flagged(self):
        files, read = _reader({"lib/a.dart": "final name = profile?.displayName ?? 'User';"})
        problems = scan_hardcoded_ui_strings(files, read)
        assert len(problems) == 1
        assert "User" in next(iter(problems.values()))

    def test_raw_colour_outside_a_palette_is_flagged(self):
        files, read = _reader({"lib/login_dialog.dart": "color: const Color(0xFF1877F2),"})
        assert len(scan_hardcoded_ui_strings(files, read)) == 1

    def test_raw_colour_inside_a_palette_passes(self):
        files, read = _reader({"lib/theme/glossum_palette.dart": "primary: const Color(0xFF4C6A8F),"})
        assert scan_hardcoded_ui_strings(files, read) == {}


class TestTappableSemantics:
    def test_unlabelled_spinner_is_flagged(self):
        files, read = _reader({"lib/a.dart": "const CircularProgressIndicator(strokeWidth: 2)"})
        assert len(scan_tappable_semantics(files, read)) == 1

    def test_labelled_spinner_passes(self):
        files, read = _reader({"lib/a.dart": "CircularProgressIndicator(semanticsLabel: l10n.loading)"})
        assert scan_tappable_semantics(files, read) == {}

    def test_tappable_without_target_or_semantics_is_flagged_twice(self):
        files, read = _reader({"lib/a.dart": "GestureDetector(onTap: () => x(), child: const Icon(Icons.add))"})
        problems = scan_tappable_semantics(files, read)
        assert len(problems) == 2

    def test_wrapped_tappable_passes(self):
        src = "Semantics(button: true, label: 'Add', child: GestureDetector(onTap: () => x(), child: MinTapTargetBox(child: const Icon(Icons.add))))"
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_double_tap_is_flagged(self):
        src = "Semantics(button: true, child: GestureDetector(onTap: a, onDoubleTap: b, child: MinTapTargetBox(child: x)))"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert sum(1 for v in problems.values() if "onDoubleTap" in v) == 1

    def test_named_context_parameter_is_flagged(self):
        files, read = _reader({"lib/a.dart": "Widget _buildCard({required BuildContext context, required String title}) { return x; }"})
        problems = scan_tappable_semantics(files, read)
        assert sum(1 for v in problems.values() if "NAMED parameter" in v) == 1

    def test_tooltip_repeating_the_semantics_label_is_flagged(self):
        src = "Semantics(button: true, label: name, child: Tooltip(message: name, child: MinTapTargetBox(child: x)))"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert sum(1 for v in problems.values() if "announced twice" in v) == 1

    def test_exclude_semantics_on_the_wrapper_closes_the_duplicate(self):
        """`excludeSemantics` on the Semantics drops every descendant node, the tooltip's included."""
        src = "Semantics(button: true, label: name, excludeSemantics: true, child: Tooltip(message: name, child: MinTapTargetBox(child: x)))"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert not any("announced twice" in v for v in problems.values())

    def test_exclude_from_semantics_on_the_tooltip_closes_the_duplicate(self):
        src = "Semantics(button: true, label: name, child: Tooltip(message: name, excludeFromSemantics: true, child: MinTapTargetBox(child: x)))"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert not any("announced twice" in v for v in problems.values())

    def test_positional_context_passes(self):
        files, read = _reader({"lib/a.dart": "Widget _buildCard(BuildContext context, {required String title}) { return x; }"})
        assert scan_tappable_semantics(files, read) == {}

    # noema_app: every tooltip of the app is one widget that keeps itself out of the semantics tree, and a second name for it.
    _QUIET = (
        "class QuietTooltip extends StatefulWidget {\n  const QuietTooltip({required this.message, required this.child});\n"
        "  State<QuietTooltip> createState() => _QuietTooltipState();\n}\n"
        "class _QuietTooltipState extends State<QuietTooltip> {\n"
        "  Widget build(BuildContext context) => Tooltip(message: widget.message, excludeFromSemantics: true, child: widget.child);\n}\n"
    )
    _FOCUS = (
        "class FocusTooltip extends StatelessWidget {\n  const FocusTooltip({required this.message, required this.child});\n"
        "  Widget build(BuildContext context) => QuietTooltip(message: message, child: child);\n}\n"
    )

    def _duplicates(self, *sources: str) -> int:
        files, read = _reader({f"lib/{i}.dart": src for i, src in enumerate(sources)})
        return sum(1 for v in scan_tappable_semantics(files, read).values() if "announced twice" in v)

    def test_a_projects_own_tooltip_that_says_nothing_aloud_is_no_duplicate(self):
        for name in ("QuietTooltip", "FocusTooltip"):
            use = f"Semantics(button: true, label: name, child: {name}(message: name, child: MinTapTargetBox(child: x)))"
            assert self._duplicates(self._QUIET, self._FOCUS, use) == 0, name

    def test_a_projects_own_tooltip_that_speaks_is_one(self):
        use = "Semantics(button: true, label: name, child: FocusTooltip(message: name, child: MinTapTargetBox(child: x)))"
        assert self._duplicates(self._QUIET.replace(" excludeFromSemantics: true,", ""), self._FOCUS, use) == 1
        # Silent in one branch only.
        assert self._duplicates(self._QUIET, self._FOCUS.replace("=> ", "=> plain ? Tooltip(message: message, child: child) : "), use) == 1
        # Defined nowhere in the scanned files: nothing is known of it.
        assert self._duplicates(use) == 1


class TestNonDirectionalLayout:
    def test_alignment_center_left_is_flagged(self):
        files, read = _reader({"lib/a.dart": "alignment: Alignment.centerLeft,"})
        assert len(scan_non_directional_layout(files, read)) == 1

    def test_directional_form_passes(self):
        files, read = _reader({"lib/a.dart": "alignment: AlignmentDirectional.centerStart,"})
        assert scan_non_directional_layout(files, read) == {}

    def test_gradient_begin_and_end_are_not_layout_sides(self):
        # A corner-to-corner sweep looks the same mirrored and has no Directional form; these
        # accounted for twenty-two of twenty-six findings on one renderer.
        src = "LinearGradient(begin: Alignment.topLeft, end: Alignment.bottomRight, colors: c)"
        files, read = _reader({"lib/a.dart": src})
        assert scan_non_directional_layout(files, read) == {}

    def test_widget_alignment_is_still_flagged(self):
        files, read = _reader({"lib/a.dart": "Align(alignment: Alignment.centerLeft, child: c)"})
        assert len(scan_non_directional_layout(files, read)) == 1

    def test_painter_file_is_skipped(self):
        files, read = _reader({"lib/widgets/painters/wave_painter.dart": "Positioned(left: 8,"})
        assert scan_non_directional_layout(files, read) == {}


class TestParseSerializeCatch:
    def test_iso_without_utc_is_flagged(self):
        files, read = _reader({"lib/m.dart": "'date': takenAt.toIso8601String(),"})
        assert len(scan_parse_serialize_catch(files, read)) == 1

    def test_utc_iso_passes(self):
        files, read = _reader({"lib/m.dart": "'date': takenAt.toUtc().toIso8601String(),"})
        assert scan_parse_serialize_catch(files, read) == {}

    def test_now_fallback_is_flagged(self):
        files, read = _reader({"lib/m.dart": "createdAt: parse(json['c']) ?? DateTime.now(),"})
        assert sum(1 for v in scan_parse_serialize_catch(files, read).values() if "?? DateTime.now()" in v) == 1

    def test_json_decode_outside_try_is_flagged(self):
        files, read = _reader({"lib/s.dart": "final data = jsonDecode(raw);"})
        assert sum(1 for v in scan_parse_serialize_catch(files, read).values() if "jsonDecode" in v) == 1

    def test_json_decode_inside_try_passes(self):
        files, read = _reader({"lib/s.dart": "try {\n  final data = jsonDecode(raw);\n} catch (e) { log(e); }"})
        assert scan_parse_serialize_catch(files, read) == {}

    def test_enum_orelse_default_is_flagged(self):
        files, read = _reader({"lib/u.dart": "values.firstWhere((v) => v.name == s, orElse: () => Theme.muted);"})
        assert sum(1 for v in scan_parse_serialize_catch(files, read).values() if "non-nullable default" in v) == 1

    def test_socket_exception_without_client_exception_is_flagged(self):
        files, read = _reader({"lib/r.dart": "try { x(); } on SocketException { return null; }"})
        assert sum(1 for v in scan_parse_serialize_catch(files, read).values() if "SocketException" in v) == 1

    def test_socket_and_client_exception_together_pass(self):
        files, read = _reader({"lib/r.dart": "try { x(); } on SocketException { a(); } on ClientException { b(); }"})
        assert scan_parse_serialize_catch(files, read) == {}


class TestProviderStateHygiene:
    def test_datetime_now_in_a_provider_is_flagged(self):
        files, read = _reader({"lib/providers/user_provider.dart": "final today = DateTime.now();"})
        assert len(scan_provider_state_hygiene(files, read)) == 1

    def test_provider_using_the_clock_seam_passes(self):
        files, read = _reader({"lib/providers/user_provider.dart": "final today = ref.watch(nowProvider);"})
        assert scan_provider_state_hygiene(files, read) == {}

    def test_repo_without_a_clock_seam_is_not_nagged(self):
        files, read = _reader({"lib/providers/user_provider.dart": "final today = DateTime.now();"})
        assert scan_provider_state_hygiene(files, read, repo_has_clock_seam=False) == {}

    def test_unawaited_prefs_write_is_flagged(self):
        files, read = _reader({"lib/a.dart": "prefs.setString('k', v);"})
        assert sum(1 for v in scan_provider_state_hygiene(files, read).values() if "neither awaited" in v) == 1

    def test_awaited_prefs_write_passes(self):
        files, read = _reader({"lib/a.dart": "await prefs.setString('k', v);"})
        assert scan_provider_state_hygiene(files, read) == {}

    def test_tostring_with_display_name_is_flagged(self):
        files, read = _reader({"lib/m.dart": "String toString() => 'Profile(name: $displayName)';"})
        assert sum(1 for v in scan_provider_state_hygiene(files, read).values() if "toString()" in v) == 1

    def test_pii_free_tostring_passes(self):
        files, read = _reader({"lib/m.dart": "String toString() => 'Profile(id: $id, settings: ${s.length})';"})
        assert scan_provider_state_hygiene(files, read) == {}


class TestRefinements:
    """Each of these was a false positive the first run produced against a real package."""

    def test_currency_code_fallback_is_not_ui_text(self):
        files, read = _reader({"lib/a.dart": "final currency = plan.currency ?? 'USD';"})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_log_message_inside_an_enum_method_is_not_a_display_string(self):
        src = (
            "enum SubscriptionStatus {\n"
            "  active,\n"
            "  expired;\n"
            "  static SubscriptionStatus parse(String raw) {\n"
            "    SharedLog.log('Unknown subscription status \"$raw\" - treated as not entitled');\n"
            "    return expired;\n"
            "  }\n"
            "}\n"
        )
        files, read = _reader({"lib/e.dart": src})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_style_definition_file_may_hold_raw_colours(self):
        files, read = _reader({"lib/theming/styles/retro_style.dart": "shadow: const Color(0x40000000),"})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_spinner_inside_a_labelled_semantics_is_not_unlabelled(self):
        src = "Semantics(liveRegion: true, label: l10n.loading, child: const Center(child: CircularProgressIndicator()))"
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_the_min_tap_target_helper_is_not_asked_to_wrap_itself(self):
        src = "class MinTapTargetBox extends StatelessWidget { Widget build(c) => GestureDetector(onTap: onTap, child: box); }"
        files, read = _reader({"lib/widgets/min_tap_target_box.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_injectable_clock_default_is_the_seam_not_the_bug(self):
        files, read = _reader({"lib/r.dart": "final at = now ?? DateTime.now();"})
        assert scan_parse_serialize_catch(files, read) == {}

    def test_parsed_timestamp_fallback_is_still_flagged(self):
        files, read = _reader({"lib/m.dart": "createdAt: DateTime.tryParse(json['created_at']) ?? DateTime.now(),"})
        assert sum(1 for v in scan_parse_serialize_catch(files, read).values() if "?? DateTime.now()" in v) == 1

    def test_list_first_fallback_is_not_an_enum_default(self):
        files, read = _reader({"lib/r.dart": "subs.firstWhere((s) => s.isActive, orElse: () => subs.first);"})
        assert scan_parse_serialize_catch(files, read) == {}

    def test_returned_preferences_write_is_awaited_by_its_caller(self):
        files, read = _reader({"lib/e.dart": "Future<void> mark(String k) => _prefs.setBool(k, true);"})
        assert scan_provider_state_hygiene(files, read) == {}

    def test_explicit_min_tap_target_constraint_counts_as_wrapping(self):
        src = (
            "GestureDetector(onTap: x, child: Semantics(button: true, child: ConstrainedBox("
            "constraints: const BoxConstraints(minHeight: AppConstants.minTapTarget), child: c)))"
        )
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_radio_role_counts_as_an_announced_role(self):
        src = (
            "Semantics(inMutuallyExclusiveGroup: true, checked: sel, label: o.label, child: "
            "GestureDetector(onTap: x, child: ConstrainedBox(constraints: BoxConstraints("
            "minHeight: AppConstants.minTapTarget), child: c)))"
        )
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_inkwell_is_not_asked_for_button_semantics(self):
        src = "InkWell(onTap: x, child: ConstrainedBox(constraints: BoxConstraints(minHeight: AppConstants.minTapTarget), child: c))"
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_bare_gesture_detector_still_needs_a_role(self):
        src = "GestureDetector(onTap: x, child: MinTapTargetBox(child: c))"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert sum(1 for v in problems.values() if "announced role" in v) == 1


class TestEnclosingSemantics:
    """Role and label come from a Semantics that ENCLOSES the widget, found by bracket nesting, not a character window."""

    # noema_app leaf_controls: the Semantics label sits far more than 400 characters above the spinner.
    _FAR = (
        "Semantics(button: true, label: label, liveRegion: checking, child: MinTapTargetBox(child: DecoratedBox("
        + ("decoration: BoxDecoration(color: c, border: Border.all(color: b)), " * 12)
        + "child: InkWell(onTap: t, child: SizedBox(child: checking ? SizedBox(child: CircularProgressIndicator(strokeWidth: 2)) : Icon(i))))))"
    )

    def test_spinner_labelled_by_a_distant_enclosing_semantics_passes(self):
        assert self._FAR.index("CircularProgressIndicator") - self._FAR.index("label:") > 600
        files, read = _reader({"lib/a.dart": self._FAR})
        assert scan_tappable_semantics(files, read) == {}

    def test_spinner_after_a_closed_sibling_semantics_is_still_flagged(self):
        src = "Column(children: [Semantics(label: l10n.title, child: Text(t)), const CircularProgressIndicator()])"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert len(problems) == 1
        assert "CircularProgressIndicator with no semanticsLabel" in next(iter(problems.values()))

    def test_label_on_a_child_of_the_enclosing_semantics_does_not_count(self):
        src = "Semantics(liveRegion: true, child: Row(children: [Tooltip(label: x), CircularProgressIndicator()]))"
        files, read = _reader({"lib/a.dart": src})
        assert len(scan_tappable_semantics(files, read)) == 1

    def test_parentheses_inside_a_string_do_not_break_the_walk(self):
        src = "Semantics(label: 'Loading (step 1 of 2)', hint: ')', child: CircularProgressIndicator())"
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_a_projects_own_semantics_widget_announces_the_role(self):
        tap = "MinTapTargetBox(child: GestureDetector(onTap: x, child: c))"
        for around in ("ControlSemantics(button: true, child: {})", "ControlSemantics.replacing(selected: on, onTap: x, label: l, child: {})"):
            files, read = _reader({"lib/a.dart": around.format(tap)})
            assert scan_tappable_semantics(files, read) == {}, around

    def test_a_link_is_a_role(self):
        files, read = _reader({"lib/a.dart": "Semantics(link: true, child: MinTapTargetBox(child: GestureDetector(onTap: x, child: c)))"})
        assert scan_tappable_semantics(files, read) == {}

    def test_a_semantics_widget_that_takes_no_role_does_not(self):
        for name in ("MergeSemantics", "ExcludeSemantics", "BlockSemantics", "ControlSemantics"):
            files, read = _reader({"lib/a.dart": f"{name}(child: MinTapTargetBox(child: GestureDetector(onTap: x, child: c)))"})
            problems = scan_tappable_semantics(files, read)
            assert sum(1 for v in problems.values() if "announced role" in v) == 1, name

    def test_gesture_detector_under_a_distant_enclosing_button_semantics_passes(self):
        src = (
            "Semantics(button: true, child: Padding("
            + "padding: EdgeInsets.all(8), " * 40
            + "child: GestureDetector(onTap: x, child: MinTapTargetBox(child: c))))"
        )
        files, read = _reader({"lib/a.dart": src})
        assert scan_tappable_semantics(files, read) == {}

    def test_gesture_detector_after_a_sibling_button_semantics_is_still_flagged(self):
        src = "Row(children: [Semantics(button: true, child: a), GestureDetector(onTap: x, child: MinTapTargetBox(child: c))])"
        files, read = _reader({"lib/a.dart": src})
        problems = scan_tappable_semantics(files, read)
        assert sum(1 for v in problems.values() if "announced role" in v) == 1


class TestNonUiLabelCalls:
    def test_retry_transient_label_is_not_a_ui_string(self):
        src = "response = await retryTransient(\n  () => client.get(Uri.parse('$baseUrl$path')),\n  label: 'GET $path',\n);"
        files, read = _reader({"lib/api_transport.dart": src})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_label_on_a_widget_is_still_flagged(self):
        src = "Chip(label: 'Retry now', onPressed: () => retryTransient(() => f(), label: 'GET x'))"
        files, read = _reader({"lib/a.dart": src})
        found = scan_hardcoded_ui_strings(files, read)
        assert len(found) == 1
        assert "Retry now" in next(iter(found.values()))

    def test_widget_label_nested_inside_a_retry_call_is_still_flagged(self):
        src = "retryTransient(() => show(Chip(label: 'Retry now')), label: 'GET x')"
        files, read = _reader({"lib/a.dart": src})
        found = scan_hardcoded_ui_strings(files, read)
        assert len(found) == 1
        assert "Retry now" in next(iter(found.values()))

    def test_the_skip_list_is_the_callers(self):
        src = "retryTransient(() => f(), label: 'GET $path');"
        files, read = _reader({"lib/a.dart": src})
        assert len(scan_hardcoded_ui_strings(files, read, non_ui_label_calls=())) == 1


class TestCommentStrippingAndKeys:
    def test_a_url_in_a_string_does_not_hide_the_rest_of_the_line(self):
        files, read = _reader({"lib/w.dart": "Text('Visit https://x.com now'); final c = Color(0xFF112233);"})
        found = scan_hardcoded_ui_strings(files, read)
        assert sum(1 for d in found.values() if "Visit https://x.com now" in d) == 1
        assert sum(1 for d in found.values() if "Color(0xFF112233)" in d) == 1

    def test_real_comments_are_still_stripped(self):
        files, read = _reader({"lib/w.dart": "// Text('Hello world')\n/* Text('Other text') /* nested */ still comment */\nfinal x = 1;"})
        assert scan_hardcoded_ui_strings(files, read) == {}

    def test_line_numbers_survive_a_block_comment(self):
        files, read = _reader({"lib/w.dart": "/*\n\n*/\nText('Hello world');"})
        (description,) = scan_hardcoded_ui_strings(files, read).values()
        assert "(line 4)" in description

    def test_a_changed_finding_gets_a_new_key(self):
        files, read = _reader({"lib/k.dart": "Text('Hello there');"})
        before = set(scan_hardcoded_ui_strings(files, read))
        files, read = _reader({"lib/k.dart": "Text('Goodbye now');"})
        after = set(scan_hardcoded_ui_strings(files, read))
        assert len(before) == len(after) == 1 and before != after

    def test_an_edit_above_a_finding_keeps_its_key(self):
        files, read = _reader({"lib/k.dart": "Text('Hello there');"})
        before = set(scan_hardcoded_ui_strings(files, read))
        files, read = _reader({"lib/k.dart": "final a = 1;\n\nText('Hello there');"})
        assert set(scan_hardcoded_ui_strings(files, read)) == before

    def test_identical_findings_in_one_file_get_distinct_keys(self):
        files, read = _reader({"lib/k.dart": "Text('Hello there');\nText('Hello there');"})
        keys = sorted(scan_hardcoded_ui_strings(files, read))
        assert len(keys) == 2 and keys[1] == keys[0] + "#1" and keys[0].startswith("lib/k.dart#")


class TestTryAndPrefsRegressions:
    def test_a_word_containing_try_is_not_a_try_block(self):
        files, read = _reader({"lib/j.dart": "final entry = 1; final retry = 2;\nfinal v = jsonDecode(s);"})
        assert sum(1 for d in scan_parse_serialize_catch(files, read).values() if "jsonDecode outside a try" in d) == 1

    def test_a_real_try_block_passes(self):
        files, read = _reader({"lib/j.dart": "try {\n  final v = jsonDecode(s);\n} catch (e) {}"})
        assert scan_parse_serialize_catch(files, read) == {}

    def test_prefs_reached_through_an_attribute_are_checked(self):
        files, read = _reader({"lib/p.dart": "void f() {\n  widget.prefs.setBool('k', true);\n  ref.read(x).prefs.setInt('n', 1);\n}"})
        assert len(scan_provider_state_hygiene(files, read)) == 2

    def test_awaited_prefs_through_an_attribute_pass(self):
        files, read = _reader({"lib/p.dart": "Future<void> f() async {\n  await widget.prefs.setBool('k', true);\n}"})
        assert scan_provider_state_hygiene(files, read) == {}


_COMPACT = (
    "class _CompactTapTarget extends StatelessWidget {\n"
    "  Widget build(BuildContext context) => ConstrainedBox(\n"
    "    constraints: const BoxConstraints(minWidth: 24, minHeight: 24),\n"
    "    child: child,\n"
    "  );\n"
    "}\n"
)
_CHIP = "Semantics(button: true, child: _CompactTapTarget(child: InkWell(onTap: go, child: Container(child: Text(n)))))\n"


class TestTargetWrappers:
    """A configured project wrapper counts only when its own definition guarantees a 24x24 target."""

    def _scan(self, src: str, **kwargs):
        files, read = _reader({"lib/a.dart": src})
        return scan_tappable_semantics(files, read, **kwargs)

    def test_verified_wrapper_counts_as_a_tap_target(self):
        assert self._scan(_COMPACT + _CHIP, target_wrappers=["_CompactTapTarget"]) == {}

    def test_the_same_wrapper_unconfigured_is_still_flagged(self):
        problems = self._scan(_COMPACT + _CHIP)
        assert [v for v in problems.values() if "no MinTapTargetBox (line 7)" in v]

    def test_a_wrapper_below_24_is_a_finding_and_does_not_exempt(self):
        problems = self._scan(_COMPACT.replace("minWidth: 24", "minWidth: 20") + _CHIP, target_wrappers=["_CompactTapTarget"])
        assert sum(1 for v in problems.values() if "_CompactTapTarget does not constrain" in v) == 1
        assert sum(1 for v in problems.values() if "no MinTapTargetBox" in v) == 1

    def test_a_wrapper_constraining_one_axis_only_does_not_exempt(self):
        problems = self._scan(_COMPACT.replace("minWidth: 24, ", "") + _CHIP, target_wrappers=["_CompactTapTarget"])
        assert sum(1 for v in problems.values() if "does not constrain" in v) == 1

    def test_an_ordinary_widget_named_as_a_wrapper_is_a_finding(self):
        src = "class Card extends StatelessWidget { Widget build(c) => Padding(padding: p, child: child); }\n"
        src += "Semantics(button: true, child: Card(child: InkWell(onTap: go, child: Icon(Icons.add))))\n"
        problems = self._scan(src, target_wrappers=["Card"])
        assert sum(1 for v in problems.values() if "wrapper Card does not constrain" in v) == 1
        assert sum(1 for v in problems.values() if "no MinTapTargetBox" in v) == 1

    def test_the_ink_of_a_verified_wrapper_needs_no_target_around_it(self):
        src = (
            "class CompactInkWell extends StatelessWidget {\n"
            "  Widget build(BuildContext context) => InkWell(\n"
            "    onTap: onTap,\n"
            "    child: ConstrainedBox(constraints: const BoxConstraints(minWidth: 24, minHeight: 24), child: Center(child: child)),\n"
            "  );\n"
            "}\n"
        )
        assert self._scan(src, target_wrappers=["CompactInkWell"]) == {}
        assert sum(1 for v in self._scan(src).values() if "no MinTapTargetBox (line 2)" in v) == 1
        outside = src + "Semantics(button: true, child: InkWell(onTap: go, child: Icon(Icons.add)))\n"
        assert sum(1 for v in self._scan(outside, target_wrappers=["CompactInkWell"]).values() if "no MinTapTargetBox (line 7)" in v) == 1

    def test_a_press_wrapper_is_asked_where_it_is_used(self):
        area = "class Area extends StatelessWidget {\n  const Area({this.onTap, this.child});\n  build(c) => GestureDetector(onTap: onTap, child: child);\n}\n"
        bare = "final a = Area(onTap: go, child: Icon(x));\n"
        whole = "final b = Semantics(button: true, child: Area(onTap: go, child: MinTapTargetBox(child: Icon(x))));\n"
        assert self._scan(area + whole, press_wrappers=["Area"]) == {}
        said = " ".join(self._scan(area + bare, press_wrappers=["Area"]).values())
        assert "Area with no announced role" in said and "no MinTapTargetBox" in said

    def test_a_press_wrapper_that_no_file_defines_is_a_finding(self):
        assert "Gone is defined in none" in " ".join(self._scan("final a = 1;\n", press_wrappers=["Gone"]).values())

    def test_a_wrapper_whose_child_floats_in_the_minimum_does_not_exempt(self):
        """`Center` lets the ink inside keep its own size: the 24 pixels are there, and a press beside the ink does nothing."""
        for loose in ("Center(widthFactor: 1, heightFactor: 1, child: child)", "Align(child: child)"):
            problems = self._scan(_COMPACT.replace("child: child", f"child: {loose}") + _CHIP, target_wrappers=["_CompactTapTarget"])
            assert sum(1 for v in problems.values() if "_CompactTapTarget centres its child" in v) == 1, loose
            assert sum(1 for v in problems.values() if "no MinTapTargetBox" in v) == 1, loose

    def test_an_undefined_wrapper_is_a_finding(self):
        problems = self._scan(_CHIP.replace("_CompactTapTarget", "_Nowhere"), target_wrappers=["_Nowhere"])
        assert sum(1 for v in problems.values() if "_Nowhere is defined in none of the scanned files" in v) == 1

    def test_a_function_wrapper_is_verified_by_its_body(self):
        src = "Widget compact(Widget child) => ConstrainedBox(constraints: BoxConstraints(minWidth: 32, minHeight: 32), child: child);\n"
        src += "Semantics(button: true, child: compact(InkWell(onTap: go, child: Icon(Icons.add))))\n"
        assert self._scan(src, target_wrappers=["compact"]) == {}


_LINK = (
    "Widget build(BuildContext context) => MouseRegion(\n"
    "  child: GestureDetector(\n"
    "    onTap: open,\n"
    "    child: Semantics(link: true, label: t, child: Text(text, style: style?.copyWith(decoration: TextDecoration.underline))),\n"
    "  ),\n"
    ");\n"
)
_MARK = "  // tap-target: inline-text - a link inside a sentence; WCAG 2.5.8 exempts inline targets\n"


class TestInlineTextMarker:
    """`// tap-target: inline-text - <reason>` exempts a text-only tappable, and nothing else."""

    def _scan(self, src: str):
        files, read = _reader({"lib/l.dart": src})
        return scan_tappable_semantics(files, read)

    def _with_marker(self, marker: str = _MARK, link: str = _LINK) -> str:
        first, rest = link.split("\n", 1)
        return first + "\n" + marker + rest

    def test_marked_text_link_passes(self):
        assert self._scan(self._with_marker()) == {}

    def test_unmarked_text_link_is_flagged(self):
        assert sum(1 for v in self._scan(_LINK).values() if "no MinTapTargetBox" in v) == 1

    def test_marker_among_other_comment_lines_still_counts(self):
        assert self._scan(self._with_marker(_MARK + "  // more prose about the link\n")) == {}

    def test_marker_separated_by_code_does_not_count(self):
        src = self._with_marker(_MARK + "  key: k,\n")
        assert sum(1 for v in self._scan(src).values() if "no MinTapTargetBox" in v) == 1

    def test_marker_without_reason_is_a_finding(self):
        problems = self._scan(self._with_marker("  // tap-target: inline-text\n"))
        assert sum(1 for v in problems.values() if "invalid inline-text" in v and "no reason" in v) == 1

    def test_marker_on_an_icon_button_is_a_finding(self):
        src = self._with_marker(link=_LINK.replace("Text(text, style: style?.copyWith(decoration: TextDecoration.underline))", "Icon(Icons.add)"))
        problems = self._scan(src)
        assert sum(1 for v in problems.values() if "invalid inline-text" in v and "Icon" in v) == 1

    def test_marker_on_padded_text_is_a_finding(self):
        src = self._with_marker(link=_LINK.replace("child: Text(", "child: Padding(padding: p, child: Text(").replace(")))),\n  ),", "))))),\n  ),"))
        problems = self._scan(src)
        assert sum(1 for v in problems.values() if "invalid inline-text" in v and "Padding" in v) == 1

    def test_marker_does_not_silence_the_role_rule(self):
        src = _MARK + "GestureDetector(\n  onTap: open,\n  child: Text(text),\n)\n"
        problems = self._scan(src)
        assert not any("MinTapTargetBox" in v or "invalid" in v for v in problems.values())
        assert sum(1 for v in problems.values() if "announced role" in v) == 1
