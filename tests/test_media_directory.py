import logging
from pathlib import Path
from types import SimpleNamespace
from Whatsapp_Chat_Exporter.__main__ import handle_media_directory


def test_handle_media_directory_trailing_slash_on_media_path(tmp_path):
    """os.path.basename('D:\\...\\WhatsApp\\') returns '' unless normalized first."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    # Trailing slash often breaks naive os.path.basename() fixes
    args = SimpleNamespace(
        media=str(source) + "/",
        output=str(output),
        move_media=False,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"


def test_handle_media_directory_relative_media_path(tmp_path, monkeypatch):
    """Ensure relative -m paths (e.g., -m 'WhatsApp') still work as before."""
    source = tmp_path / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir()
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        media="WhatsApp",
        output=str(output),
        move_media=False,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"


def test_handle_media_directory_skips_when_destination_actually_exists(tmp_path, caplog):
    """Verify the skip logic still triggers when <output>/WhatsApp genuinely exists."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    existing_dest = output / "WhatsApp"

    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("new_media")
    existing_dest.mkdir(parents=True)
    (existing_dest / "photo.jpg").write_text("old_media")

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=False,
    )

    with caplog.at_level(logging.INFO):
        handle_media_directory(args)

    assert "already exists in output directory" in caplog.text
    assert (existing_dest / "photo.jpg").read_text() == "old_media"


def test_handle_media_directory_moves_absolute_media_path(tmp_path):
    """Verify move_media=True moves the folder and removes the source."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "photo.jpg").write_text("media")
    output.mkdir()

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=True,
    )

    handle_media_directory(args)

    assert (output / "WhatsApp" / "photo.jpg").read_text() == "media"
    assert not source.exists()


def test_handle_media_directory_separated_media_skips_original_tree(tmp_path):
    """In separated mode only the referenced folders are copied (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message").mkdir()
    (source / "Message" / "photo.jpg").write_text("original tree media")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    (source / "thumbnails").mkdir()
    (source / "thumbnails" / "abc.png").write_text("thumbnail")
    (source / "vCards").mkdir()
    (source / "vCards" / "Alice.vcf").write_text("vcard")
    output.mkdir()

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert (dest / "thumbnails" / "abc.png").read_text() == "thumbnail"
    assert (dest / "vCards" / "Alice.vcf").read_text() == "vcard"
    assert not (dest / "Message").exists()


def test_handle_media_directory_separated_media_refreshes_existing_output(tmp_path):
    """Re-runs refresh generated folders even when <OUTPUT>/<MEDIA> exists (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("fresh")
    (source / "vCards").mkdir()
    (source / "vCards" / "Alice.vcf").write_text("fresh vcard")

    existing_dest = output / "WhatsApp"
    existing_dest.mkdir(parents=True)
    (existing_dest / "separated" / "Alice").mkdir(parents=True)
    (existing_dest / "separated" / "Alice" / "img.jpg").write_text("stale")
    (existing_dest / "vCards").mkdir()
    (existing_dest / "vCards" / "Alice.vcf").write_text("stale vcard")

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    assert (existing_dest / "separated" / "Alice" / "img.jpg").read_text() == "fresh"
    assert (existing_dest / "vCards" / "Alice.vcf").read_text() == "fresh vcard"


def test_handle_media_directory_separated_media_ios_folders(tmp_path):
    """iOS exports reference separated/, Media/Profile/ and Message/vCards/ (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message" / "Media").mkdir(parents=True)
    (source / "Message" / "Media" / "notes.txt").write_text("original tree media")
    (source / "Message" / "vCards").mkdir()
    (source / "Message" / "vCards" / "Alice.vcf").write_text("vcard")
    (source / "Media" / "Profile").mkdir(parents=True)
    (source / "Media" / "Profile" / "Photo.jpg").write_text("avatar")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=True,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert (dest / "Media" / "Profile" / "Photo.jpg").read_text() == "avatar"
    assert (dest / "Message" / "vCards" / "Alice.vcf").read_text() == "vcard"
    assert not (dest / "Message" / "Media").exists()


def test_handle_media_directory_separated_media_missing_folder_tolerated(tmp_path):
    """A missing generated folder is skipped instead of failing the export (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert not (dest / "vCards").exists()


def test_handle_media_directory_move_media_wins_over_separated_media(tmp_path):
    """--move-media still moves the complete folder, even in separated mode (#239)."""
    source = tmp_path / "source" / "WhatsApp"
    output = tmp_path / "output"
    source.mkdir(parents=True)
    (source / "Message").mkdir()
    (source / "Message" / "photo.jpg").write_text("media")
    (source / "separated" / "Alice").mkdir(parents=True)
    (source / "separated" / "Alice" / "img.jpg").write_text("separated media")
    output.mkdir()

    args = SimpleNamespace(
        media=str(source),
        output=str(output),
        move_media=True,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    dest = output / "WhatsApp"
    assert (dest / "Message" / "photo.jpg").read_text() == "media"
    assert (dest / "separated" / "Alice" / "img.jpg").read_text() == "separated media"
    assert not source.exists()


def test_separated_media_copies_only_referenced_subdirs(tmp_path: Path):
    media_dir = tmp_path / "WhatsApp"
    (media_dir / "Media" / "WhatsApp Images").mkdir(parents=True)
    (media_dir / "Media" / "WhatsApp Images" / "raw.jpg").write_bytes(b"raw")
    (media_dir / "separated" / "Alice").mkdir(parents=True)
    (media_dir / "separated" / "Alice" / "img.jpg").write_bytes(b"sep")
    (media_dir / "thumbnails").mkdir(parents=True)
    (media_dir / "thumbnails" / "t.png").write_bytes(b"thumb")
    (media_dir / "vCards").mkdir(parents=True)
    (media_dir / "vCards" / "a.vcf").write_text("BEGIN:VCARD", encoding="utf-8")

    out_dir = tmp_path / "out"
    out_dir.mkdir()
    args = SimpleNamespace(
        media=str(media_dir),
        output=str(out_dir),
        separate_media=True,
        move_media=False,
    )
    handle_media_directory(args)

    assert (out_dir / "WhatsApp" / "separated" / "Alice" / "img.jpg").is_file()
    assert (out_dir / "WhatsApp" / "thumbnails" / "t.png").is_file()
    assert (out_dir / "WhatsApp" / "vCards" / "a.vcf").is_file()
    assert not (out_dir / "WhatsApp" / "Media" / "WhatsApp Images" / "raw.jpg").exists()



def test_handle_media_directory_separated_media_already_in_output(tmp_path, monkeypatch):
    """-m WhatsApp -o . : the media directory is the output's, nothing is copied onto itself."""
    media = tmp_path / "WhatsApp"
    (media / "separated" / "Alice").mkdir(parents=True)
    (media / "separated" / "Alice" / "img.jpg").write_text("media")
    (media / "vCards").mkdir()
    (media / "vCards" / "Alice.vcf").write_text("vcard")

    monkeypatch.chdir(tmp_path)
    args = SimpleNamespace(
        media="WhatsApp",
        output=".",
        move_media=False,
        separate_media=True,
        ios=False,
    )

    handle_media_directory(args)

    assert (media / "separated" / "Alice" / "img.jpg").read_text() == "media"
    assert (media / "vCards" / "Alice.vcf").read_text() == "vcard"
