"""--embed-exif without --create-separated-media processes each file in place."""
from unittest.mock import patch

from Whatsapp_Chat_Exporter import media_timestamp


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
