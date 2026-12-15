"""The first row of the media query must be processed like the others."""
from unittest.mock import patch

from Whatsapp_Chat_Exporter import android_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection


class FakeCursor:
    def __init__(self, rows):
        self.rows = list(rows)

    def fetchone(self):
        return self.rows.pop(0) if self.rows else None


class FakeDb:
    def cursor(self):
        return None


def test_media_processes_every_row_including_the_first(tmp_path):
    rows = [{"message_row_id": 1}, {"message_row_id": 2}, {"message_row_id": 3}]
    seen = []
    with patch.object(android_handler, "_get_media_count", return_value=len(rows)), \
            patch.object(android_handler, "_get_media_cursor_legacy", return_value=FakeCursor(rows)), \
            patch.object(android_handler, "_process_single_media",
                         side_effect=lambda data, content, *a, **k: seen.append(content["message_row_id"])):
        android_handler.media(FakeDb(), ChatCollection(), str(tmp_path), None, (None, None), None)
    assert seen == [1, 2, 3]
