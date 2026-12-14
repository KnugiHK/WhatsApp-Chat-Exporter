"""--embed-exif without --create-separated-media processes each file in place."""
import sys
import pytest
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import patch
from Whatsapp_Chat_Exporter import media_timestamp


def windows_fromtimestamp(timestamp, tz=None):
    """Mimic Windows: datetime.fromtimestamp rejects negative timestamps."""
    if timestamp < 0:
        raise OSError(22, "Invalid argument")
    return datetime.fromtimestamp(timestamp, tz)


def test_in_place_does_not_copy_onto_itself(tmp_path):
    photo = tmp_path / "IMG-20240101-WA0001.jpg"
    photo.write_bytes(b"not really a jpeg")
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True) as embed:
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(photo), 1704067200, 0, embed_exif=True, rename_media=False)
    assert final == str(photo)
    assert photo.read_bytes() == b"not really a jpeg"
    embed.assert_called_once_with(str(photo), 1704067200, 0)


def test_copy_to_another_path_still_copies(tmp_path):
    photo = tmp_path / "a.jpg"
    photo.write_bytes(b"x")
    dest = tmp_path / "sep" / "a.jpg"
    dest.parent.mkdir()
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True):
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(dest), 1704067200, 0, embed_exif=True, rename_media=False)
    assert final == str(dest) and dest.read_bytes() == b"x" and photo.exists()


@pytest.mark.parametrize("timestamp", [None, 0, -2064145.68])
def test_unusable_timestamps_skip_the_timestamp_operations(tmp_path, timestamp):
    """Missing and pre-epoch timestamps (#75/#19) copy without renaming or EXIF."""
    photo = tmp_path / "IMG-1.jpg"
    photo.write_bytes(b"x")
    dest = tmp_path / "sep" / "IMG-1.jpg"
    dest.parent.mkdir()
    with patch.object(media_timestamp, "embed_exif_timestamp", return_value=True) as embed:
        final = media_timestamp.process_media_with_timestamp(
            str(photo), str(dest), timestamp, 0, embed_exif=True, rename_media=True)
    assert final == str(dest) and dest.read_bytes() == b"x"
    embed.assert_not_called()


def test_valid_timestamp_renames_the_file(tmp_path):
    photo = tmp_path / "IMG-1.jpg"
    photo.write_bytes(b"x")
    final = media_timestamp.process_media_with_timestamp(
        str(photo), str(photo), 1704067200, 0, embed_exif=False, rename_media=True)
    assert final == str(tmp_path / "2024-01-01_00-00-00_IMG-1.jpg")


@pytest.mark.parametrize("formatter, expected", [
    (media_timestamp.format_timestamp_for_filename, "1970-01-01_00-00-00"),
    (media_timestamp.format_timestamp_for_exif, "1970:01:01 00:00:00"),
])
def test_formatters_fall_back_to_the_epoch_for_out_of_range_values(formatter, expected):
    # Millisecond-scale values are out of fromtimestamp's range on every platform.
    assert formatter(1672531200000, 0) == expected


def test_formatters_render_pre_epoch_timestamps_on_posix():
    # POSIX happily renders negative timestamps (here in UTC); Windows instead
    # raises OSError 22, which the next test covers through the epoch fallback.
    if sys.platform == "win32":
        pytest.skip("Windows raises OSError 22 for negative timestamps")
    assert media_timestamp.format_timestamp_for_filename(-2064145.68, 0) == "1969-12-08_02-37-34"
    assert media_timestamp.format_timestamp_for_exif(-2064145.68, 0) == "1969:12:08 02:37:34"


def test_formatters_survive_the_windows_oserror():
    with patch.object(media_timestamp, "datetime",
                      SimpleNamespace(fromtimestamp=windows_fromtimestamp)):
        assert media_timestamp.format_timestamp_for_filename(-2064145.68, 0) == "1970-01-01_00-00-00"
        assert media_timestamp.format_timestamp_for_exif(-2064145.68, 0) == "1970:01:01 00:00:00"
