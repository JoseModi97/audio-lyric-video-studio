from lyric_studio.adlibs import detect_adlibs, split_adlib_reference
from lyric_studio.alignment import align_reference
from lyric_studio.project import Cue, WordTiming


def heard(*words: tuple[int, int, str, float]) -> Cue:
    timings = [WordTiming(*word) for word in words]
    text = " ".join(word.text for word in timings)
    return Cue(timings[0].start_ms, max(word.end_ms for word in timings), text, words=timings, detected_text=text)


def test_marked_reference_keeps_regular_parentheses_and_section_headings():
    official, adlibs = split_adlib_reference(
        "[Verse]\nLead (spoken) line [Ad-lib: Oh!] continues\n"
        "[Ad-lib] Näyo!\n[Ad-libs]\nAha\nYa ya\n[/Ad-libs]\n"
        "Another [adlib] say it [/adlib] official line\n"
        "[Adlibs]\nOy!\n[Chorus]\nEnd of the line\n"
        "[ad-lib] Go! [/ad-lib] And then [Ad-lib: Hey!] we leave"
    )

    assert official == (
        "[Verse]\nLead (spoken) line continues\nAnother official line\n[Chorus]\nEnd of the line\nAnd then we leave"
    )
    assert adlibs == ["Oh!", "Näyo!", "Aha", "Ya ya", "say it", "Oy!", "Go!", "Hey!"]


def test_automatic_interjection_overlaps_official_caption_and_keeps_observed_times():
    raw = [heard(
        (100, 250, "Look", .98), (250, 400, "up", .98), (410, 730, "Yeah!", .98),
        (570, 760, "at", .98), (760, 980, "stars", .98),
    )]
    official = align_reference(raw, "Look up at stars.")

    adlib, = detect_adlibs(raw, official)

    assert official[0].text == "Look up at stars."
    assert (official[0].start_ms, official[0].end_ms) == (100, 980)
    assert (adlib.start_ms, adlib.end_ms, adlib.text, adlib.alignment_status) == (410, 730, "Yeah!", "review")
    assert adlib.words == [raw[0].words[2]]


def test_low_confidence_and_unrelated_speech_do_not_become_adlibs():
    raw = [
        heard((100, 270, "Quiet", .98), (300, 510, "hey", .97), (550, 700, "rain", .98)),
        heard((1400, 1620, "Oh", .97), (1630, 1800, "what", .98), (1830, 2110, "happened", .91)),
        heard((2900, 3120, "yeah", .48)),
        heard((4100, 4330, "I", .93), (4370, 4550, "heard", .98), (4590, 4760, "you", .98)),
    ]
    official = align_reference(raw, "Quiet deep rain.")

    assert official[0].unmatched_reference == ["deep"]
    assert detect_adlibs(raw, official) == []
    assert detect_adlibs([heard((400, 650, "Yeah!", .98))], []) == []


def test_authored_lyrics_use_secondary_overlap_and_remove_shared_lead_from_candidates():
    primary = [heard((100, 380, "Blue", .98), (400, 740, "skies", .97))]
    secondary = [heard(
        (105, 375, "blue", .95), (230, 380, "nayo", .91), (385, 610, "sana", .93), (413, 712, "skies", .90),
    )]
    official = align_reference(primary, "Blue skies")

    adlib, = detect_adlibs(primary, official, ["Blue", "Näyo sana!"], secondary=secondary)

    assert adlib.text == adlib.reference_text == "Näyo sana!"
    assert adlib.detected_text == "nayo sana"
    assert (adlib.start_ms, adlib.end_ms, adlib.alignment_status) == (230, 610, "adlib")
    assert [(word.start_ms, word.end_ms, word.text) for word in adlib.words] == [
        (230, 380, "Näyo"), (385, 610, "sana"),
    ]


def test_words_from_separate_streams_are_not_combined_into_an_authored_match():
    primary = [heard((1000, 1200, "unbelievably", .98))]
    secondary = [heard((1210, 1450, "beautiful", .95))]

    assert detect_adlibs(primary, [], ["Unbelievably beautiful"], secondary=secondary) == []


def test_reference_free_detection_requires_independent_backing_evidence():
    primary = [heard((100, 360, "Oh", .96), (380, 730, "star", .96))]
    secondary = [heard((110, 365, "oh", .98), (420, 680, "yeah", .91))]

    adlib, = detect_adlibs(primary, primary, secondary=secondary)

    assert (adlib.start_ms, adlib.end_ms, adlib.text, adlib.alignment_status) == (420, 680, "yeah", "review")
    assert detect_adlibs(primary, primary) == []


def test_independent_overlapping_phrase_can_use_words_beyond_common_interjections():
    primary = [heard((100, 500, "Mawingu", .97), (510, 950, "yanakuja", .98))]
    secondary = [
        heard((230, 470, "Twende", .76), (510, 750, "sasa!", .96)),
        heard((2400, 2630, "Another", .95), (2670, 2880, "voice", .96)),
    ]
    adlib, = detect_adlibs(primary, primary, secondary=secondary)
    assert (adlib.start_ms, adlib.end_ms, adlib.text) == (230, 750, "Twende sasa!")
    assert detect_adlibs(primary, primary, secondary=[
        heard((230, 470, "Twende", .74), (510, 750, "sasa!", .99)),
    ]) == []


def test_independent_interjection_overlapping_an_observed_lyric_survives_other_lyric_uncertainty():
    primary = [heard((100, 380, "Clouds", .98), (480, 780, "gather", .96))]
    secondary = [heard((185, 340, "Oh", .95))]
    official = align_reference(primary, "Clouds slowly gather")

    adlib, = detect_adlibs(primary, official, secondary=secondary)

    assert official[0].unmatched_reference == ["slowly"]
    assert (adlib.start_ms, adlib.end_ms, adlib.text) == (185, 340, "Oh")


def test_best_supported_occurrence_is_kept_once_across_streams():
    primary = [heard((100, 300, "Lead", .98), (350, 510, "oh", .81), (530, 670, "yeah", .90))]
    secondary = [heard((365, 525, "oh", .98), (542, 660, "yeah", .97))]
    official = align_reference(primary, "Lead")

    explicit, = detect_adlibs(primary, official, ["Oh yeah!"], secondary=secondary)
    automatic, = detect_adlibs(primary, official, secondary=secondary)

    assert (explicit.start_ms, explicit.end_ms, explicit.alignment_status) == (365, 660, "adlib")
    assert (automatic.start_ms, automatic.end_ms, automatic.alignment_status) == (365, 660, "review")


def test_partial_secondary_duplicate_keeps_only_distinct_words():
    primary = [heard((100, 220, "Lead", .98), (450, 520, "Yeah", .98))]
    secondary = [heard((300, 390, "Oh", .95), (460, 530, "yeah", .95))]
    official = align_reference(primary, "Lead")

    adlib, = detect_adlibs(primary, official, secondary=secondary)

    assert (adlib.start_ms, adlib.end_ms, adlib.text) == (300, 530, "Oh yeah")


def test_repeated_annotation_preserves_distinct_matches_and_ambiguity():
    raw = [heard((200, 390, "Come", .94), (410, 590, "on", .93), (1100, 1300, "come", .97), (1320, 1550, "on", .92))]

    ambiguous, = detect_adlibs(raw, [], ["Come on!"])
    repeated = detect_adlibs(raw, [], ["Come on!", "Come on!"])

    assert ambiguous.alignment_status == "review"
    assert [(cue.start_ms, cue.end_ms, cue.alignment_status) for cue in repeated] == [
        (200, 590, "adlib"), (1100, 1550, "adlib"),
    ]


def test_explicit_whole_segment_has_review_timing_and_unheard_reference_is_omitted():
    raw = [Cue(650, 1300, "Café time!", confidence=.98)]

    adlib, = detect_adlibs(raw, [], ["Café time!", "Never heard", "time"])

    assert (adlib.start_ms, adlib.end_ms, adlib.alignment_status) == (650, 1300, "review")
    assert adlib.words == []
    assert adlib.text == "Café time!"
