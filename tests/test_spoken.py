import pytest

from jarvis.voice.spoken import ordinal, spoken, words, year


@pytest.mark.parametrize("written, said", [
    ("Your standup is at 9:00 tomorrow.", "Your standup is at nine o'clock tomorrow."),
    ("Doors open at 6pm.", "Doors open at six PM."),
    ("It's 9:05 a.m. now.", "It's nine oh five AM now."),
    ("See you at 6 p.m. Then dinner.", "See you at six PM. Then dinner."),
    ("Lunch at 12:00 PM, back by 1:30.", "Lunch at noon, back by one thirty."),
    ("The alarm is at 12:00 AM.", "The alarm is at midnight."),
    ("Moved to 21:15.", "Moved to nine fifteen PM."),
    ("The Rockets beat the Suns 121-110.", "The Rockets beat the Suns one twenty-one to one ten."),
    ("Expect 3-5 days of rain.", "Expect three to five days of rain."),
    ("A 58% chance, high of 77°F, low of -4°C.",
     "A fifty-eight percent chance, high of seventy-seven degrees Fahrenheit, low of minus four degrees Celsius."),
    ("Up 2.5% to $412.37.", "Up two point five percent to four hundred twelve dollars and thirty-seven cents."),
    ("A market cap of $1.3T and $20 fees.", "A market cap of one point three trillion dollars and twenty dollars fees."),
    ("Only $0.99 shipping.", "Only ninety-nine cents shipping."),
    ("The game is on Dec 14 at 3 PM.", "The game is on December fourteenth at three PM."),
    ("Born December 14th, 2026.", "Born December fourteenth, twenty twenty-six."),
    ("Due on 3/5, filed 12/14/2026.", "Due on March fifth, filed December fourteenth, twenty twenty-six."),
    ("On 2026-12-14 it opens.", "On December fourteenth, twenty twenty-six it opens."),
    ("Mix 1/2 cup; open 24/7; rated 8/10.", "Mix a half cup; open twenty-four seven; rated eight out of ten."),
    ("Patch 12.1.7 is out.", "Patch twelve point one point seven is out."),
    ("Call 713-555-1234.", "Call seven one three, five five five, one two three four."),
    ("In the 1990s and the 2020s.", "In the nineteen nineties and the twenty twenties."),
    ("She was 1st and he was 22nd.", "She was first and he was twenty-second."),
    ("15 mph winds, 3.2 GB free.", "fifteen miles per hour winds, three point two gigabytes free."),
    ("13,302 cases in 2026.", "thirteen thousand three hundred two cases in twenty twenty-six."),
    ("In 1998 there were 2048 people.", "In nineteen ninety-eight there were two thousand forty-eight people."),
    ("Q3 grew & ~40 items, 5+ years.", "Q three grew and about forty items, five plus years."),
    ("Room #3, at https://x.y/z.", "Room number three, at the link."),
    ("COVID-19", "COVID-nineteen"),
])
def test_written_to_spoken(written, said):
    assert spoken(written) == said


def test_number_words():
    assert words(0) == "zero" and words(115) == "one hundred fifteen"
    assert words(1_000_001) == "one million one"
    assert ordinal(1) == "first" and ordinal(12) == "twelfth" and ordinal(40) == "fortieth" and ordinal(103) == "one hundred third"
    assert year(2005) == "two thousand five" and year(1900) == "nineteen hundred" and year(1905) == "nineteen oh five"


def test_plain_words_are_left_alone():
    text = "Good evening, sir. The garage is closed and the lights are off."
    assert spoken(text) == text


def test_phrases_one_sentence_at_a_time_with_human_pauses():
    from jarvis.voice.engines import PARAGRAPH_PAUSE, PAUSE, phrases
    text = ("Good morning, sir. It's 65 degrees. Clear skies? A high of 77!\n\n"
            "Locally, the council meets at 7:00. Is that all?")
    assert phrases(text) == [
        ("Good morning, sir.", PAUSE["."]),
        ("It's sixty-five degrees.", PAUSE["."]),
        ("Clear skies?", PAUSE["?"]),                     # longer after a question
        ("A high of seventy-seven!", PARAGRAPH_PAUSE),    # longest between paragraphs
        ("Locally, the council meets at seven o'clock.", PAUSE["."]),
        ("Is that all?", 0.0),                            # nothing after the end
    ]


def test_a_very_long_sentence_is_split_at_commas():
    from jarvis.voice.engines import LONG_SENTENCE, PAUSE, phrases
    long = ("The front door sensor triggered four times starting at two o'clock, the back door opened "
            "seven times starting just before two, the deadbolt was unlocked four times overnight, "
            "and the doorbell saw motion seventy-eight times with a person detected four times.")
    out = phrases(long)
    assert len(out) > 1 and all(len(w) <= LONG_SENTENCE for w, _ in out)
    assert out[0][0].endswith(",") and out[0][1] == PAUSE[","]
    assert " ".join(w for w, _ in out) == long


def test_pause_is_added_after_a_phrase():
    import numpy as np
    from jarvis.voice.engines import with_pause
    assert len(with_pause(np.ones(100, dtype=np.int16), 1000, 0.5)) == 600


def test_scores_are_said_like_a_commentator():
    assert spoken("Utah beat Milwaukee 136-109, Cleveland 105-108, New York 112-105.") == (
        "Utah beat Milwaukee one thirty-six to one oh nine, Cleveland one oh five to one oh eight, "
        "New York one twelve to one oh five.")
    assert spoken("The Texans won 24-17.") == "The Texans won twenty-four to seventeen."
    assert spoken("Between 100-200 people.") == "Between one hundred to two hundred people."
