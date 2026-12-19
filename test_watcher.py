import unittest

import watcher


def make_imax_row8(total: int = 38) -> dict:
    # Mirrors real Cinema City IMAX VOLVO row 8: col 2 -> seat 38, col 39 -> seat 1
    seats = {}
    for col in range(2, 2 + total):
        seat_num = 40 - col
        seats[str(col)] = {
            "rd": {"cx": 120 + (col - 2) * 60, "cy": 500, "svga": 4},
            "n": str(seat_num),
            "tg": 1,
        }
    return {"S": {"1": {"G": {"0": {"R": {"8": {"n": "8", "S": seats}}}}}}}


class WatcherTests(unittest.TestCase):
    def test_find_blocks_prefers_center(self) -> None:
        row_seats = watcher.extract_row_seats(make_imax_row8(), target_row=8)
        self.assertEqual(len(row_seats), 38)

        # Free: seats 15..24 (10 contiguous seats) + seats 33..38 (6 contiguous edge seats)
        free_nums = set(range(15, 25)) | set(range(33, 39))
        free_keys = {s.key for s in row_seats if s.numeric_label in free_nums}

        blocks = watcher.find_contiguous_blocks(
            row_seats, free_keys, seat_count=6, center_seat=19.5
        )
        self.assertTrue(blocks)
        self.assertEqual(blocks[0].display_range, "17–22")
        self.assertEqual(blocks[0].center_distance, 0.0)
        # Edge block 33-38 is ranked last
        self.assertEqual(blocks[-1].display_range, "33–38")

    def test_find_blocks_rejects_aisle_gap(self) -> None:
        seatplan = {
            "S": {
                "1": {
                    "G": {
                        "0": {
                            "R": {
                                "8": {
                                    "n": "8",
                                    "S": {
                                        "1": {"rd": {"cx": 100, "cy": 0}, "n": "6"},
                                        "2": {"rd": {"cx": 160, "cy": 0}, "n": "5"},
                                        "3": {"rd": {"cx": 220, "cy": 0}, "n": "4"},
                                        # Aisle gap of 180px (normal step is 60px)
                                        "4": {"rd": {"cx": 400, "cy": 0}, "n": "3"},
                                        "5": {"rd": {"cx": 460, "cy": 0}, "n": "2"},
                                        "6": {"rd": {"cx": 520, "cy": 0}, "n": "1"},
                                    },
                                }
                            }
                        }
                    }
                }
            }
        }
        row_seats = watcher.extract_row_seats(seatplan, target_row=8)
        free_keys = {s.key for s in row_seats}
        blocks = watcher.find_contiguous_blocks(
            row_seats, free_keys, seat_count=6, center_seat=3.5
        )
        self.assertEqual(blocks, [])

    def test_find_blocks_excludes_wheelchair(self) -> None:
        seatplan = make_imax_row8(10)
        seatplan["S"]["1"]["G"]["0"]["R"]["8"]["S"]["6"]["hc"] = 1
        row_seats = watcher.extract_row_seats(seatplan, target_row=8)
        free_keys = {s.key for s in row_seats}
        blocks = watcher.find_contiguous_blocks(
            row_seats, free_keys, seat_count=6, center_seat=5.5, exclude_wheelchair=True
        )
        self.assertEqual(blocks, [])

    def test_time_window_inclusive(self) -> None:
        self.assertTrue(watcher.is_time_in_window("2027-01-10T16:00:00", "16:00", "20:00"))
        self.assertTrue(watcher.is_time_in_window("2027-01-10T19:00:00", "16:00", "20:00"))
        self.assertTrue(watcher.is_time_in_window("2027-01-10T20:00:00", "16:00", "20:00"))
        self.assertFalse(watcher.is_time_in_window("2027-01-10T15:59:00", "16:00", "20:00"))
        self.assertFalse(watcher.is_time_in_window("2027-01-10T20:01:00", "16:00", "20:00"))

    def test_date_range(self) -> None:
        self.assertFalse(watcher.is_date_in_range("2026-12-30", "2027-01-01", None))
        self.assertTrue(watcher.is_date_in_range("2027-01-01", "2027-01-01", None))
        self.assertTrue(watcher.is_date_in_range("2027-01-28", "2027-01-01", None))

    def test_imax_detection_and_language_agnostic(self) -> None:
        ev_imax_sub = {
            "auditorium": "IMAX VOLVO",
            "auditoriumTinyName": "IMAX",
            "attributeIds": ["2d", "70-mm", "subbed"],
            "languages": {"original": ["en"], "dubbed": [], "subtitles": ["cs"]},
        }
        ev_imax_dub = {
            "auditorium": "IMAX VOLVO",
            "auditoriumTinyName": "IMAX",
            "attributeIds": ["2d", "dubbed"],
            "languages": {"original": ["en"], "dubbed": ["cs"], "subtitles": []},
        }
        ev_2d = {
            "auditorium": "Sál 01",
            "auditoriumTinyName": "01",
            "attributeIds": ["2d", "subbed"],
            "languages": {"original": ["en"], "dubbed": [], "subtitles": ["cs"]},
        }
        self.assertTrue(watcher.is_imax_event(ev_imax_sub))
        self.assertTrue(watcher.is_imax_event(ev_imax_dub))
        self.assertFalse(watcher.is_imax_event(ev_2d))
        self.assertIn("titulky CS", watcher.format_language(ev_imax_sub))
        self.assertIn("dabing CS", watcher.format_language(ev_imax_dub))

    def test_dedup_alerts_only_on_new_or_better_center(self) -> None:
        row_seats = watcher.extract_row_seats(make_imax_row8(), target_row=8)
        edge_block = watcher.find_contiguous_blocks(
            row_seats,
            {s.key for s in row_seats if s.numeric_label in range(1, 7)},
            6,
            19.5,
        )[0]
        center_block = watcher.find_contiguous_blocks(
            row_seats,
            {s.key for s in row_seats if s.numeric_label in range(17, 23)},
            6,
            19.5,
        )[0]

        m_edge = watcher.ShowtimeMatch(
            presentation_id="123",
            date="2027-01-05",
            start_time="19:00",
            auditorium="IMAX VOLVO",
            language_label="70mm 2D | EN, titulky CS",
            price_czk=623,
            booking_url="https://tickets.cinemacity.cz/order/123?lang=cs",
            best_block=edge_block,
            all_blocks_count=1,
            total_free_in_row=6,
        )
        m_center = watcher.ShowtimeMatch(
            **{**m_edge.__dict__, "best_block": center_block}
        )

        state: dict = {"alerted": {}}
        notify, reason = watcher.should_notify(state, m_edge)
        self.assertTrue(notify)
        self.assertEqual(reason, "new_showtime")

        state["alerted"]["123"] = {
            "date": "2027-01-05",
            "signature": edge_block.signature,
            "center_distance": edge_block.center_distance,
            "still_available": True,
        }
        notify2, _ = watcher.should_notify(state, m_edge)
        self.assertFalse(notify2)

        notify3, reason3 = watcher.should_notify(state, m_center)
        self.assertTrue(notify3)
        self.assertEqual(reason3, "better_center")

    def test_telegram_message_format(self) -> None:
        row_seats = watcher.extract_row_seats(make_imax_row8(), target_row=8)
        block = watcher.find_contiguous_blocks(
            row_seats,
            {s.key for s in row_seats if s.numeric_label in range(17, 23)},
            6,
            19.5,
        )[0]
        match = watcher.ShowtimeMatch(
            presentation_id="999",
            date="2027-01-02",
            start_time="19:00",
            auditorium="IMAX VOLVO",
            language_label="70mm 2D | EN, titulky CS",
            price_czk=623,
            booking_url="https://tickets.cinemacity.cz/order/999?lang=cs",
            best_block=block,
            all_blocks_count=4,
            total_free_in_row=20,
        )
        text = watcher.format_telegram_message(match, "Duna: část třetí", 6)
        self.assertIn("17–22", text)
        self.assertIn("přímo uprostřed", text)
        self.assertIn("3 738 Kč", text)
        self.assertIn("https://tickets.cinemacity.cz/order/999?lang=cs", text)


if __name__ == "__main__":
    unittest.main()
