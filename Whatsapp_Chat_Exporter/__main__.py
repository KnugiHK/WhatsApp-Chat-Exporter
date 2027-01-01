#!/usr/bin/python3

import io
import os
import sqlite3
import shutil
import json
import string
import glob
import logging
import sys
import importlib.metadata
from functools import partial
from Whatsapp_Chat_Exporter import android_crypt, exported_handler, android_handler
from Whatsapp_Chat_Exporter import ios_crypt, ios_handler, ios_media_handler
from Whatsapp_Chat_Exporter.data_model import ChatCollection, ChatStore, Timing
from Whatsapp_Chat_Exporter.utility import (
    APPLE_TIME,
    Crypt,
    _infer_own_users_from_db,
    _load_own_identity,
    get_call_log_selection,
    get_message_mentions_selection,
    get_reactions_selection,
)
from Whatsapp_Chat_Exporter.utility import readable_to_bytes, safe_name, bytes_to_readable
from Whatsapp_Chat_Exporter.utility import import_from_json, incremental_merge, check_update
from Whatsapp_Chat_Exporter.utility import telegram_json_format, convert_time_unit, DbType, FilterType
from Whatsapp_Chat_Exporter.utility import build_chat_filter, check_jid_map, get_lid_map
from Whatsapp_Chat_Exporter.utility import get_transcription_selection, get_media_caption_selection
from Whatsapp_Chat_Exporter.utility import validate_media_folder, Device
from argparse import ArgumentParser, SUPPRESS
from datetime import datetime
from getpass import getpass
from tqdm import tqdm
from sys import exit
from Whatsapp_Chat_Exporter.vcards_contacts import ContactsFromVCards


__version__ = importlib.metadata.version("whatsapp_chat_exporter")
WTSEXPORTER_BANNER = f"""========================================================================================================
                  ██╗    ██╗██╗  ██╗ █████╗ ████████╗███████╗ █████╗ ██████╗ ██████╗
                  ██║    ██║██║  ██║██╔══██╗╚══██╔══╝██╔════╝██╔══██╗██╔══██╗██╔══██╗
                  ██║ █╗ ██║███████║███████║   ██║   ███████╗███████║██████╔╝██████╔╝
                  ██║███╗██║██╔══██║██╔══██║   ██║   ╚════██║██╔══██║██╔═══╝ ██╔═══╝
                  ╚███╔███╔╝██║  ██║██║  ██║   ██║   ███████║██║  ██║██║     ██║
                   ╚══╝╚══╝ ╚═╝  ╚═╝╚═╝  ╚═╝   ╚═╝   ╚══════╝╚═╝  ╚═╝╚═╝     ╚═╝

 ██████╗██╗  ██╗ █████╗ ████████╗    ███████╗██╗  ██╗██████╗  ██████╗ ██████╗ ████████╗███████╗██████╗
██╔════╝██║  ██║██╔══██╗╚══██╔══╝    ██╔════╝╚██╗██╔╝██╔══██╗██╔═══██╗██╔══██╗╚══██╔══╝██╔════╝██╔══██╗
██║     ███████║███████║   ██║       █████╗   ╚███╔╝ ██████╔╝██║   ██║██████╔╝   ██║   █████╗  ██████╔╝
██║     ██╔══██║██╔══██║   ██║       ██╔══╝   ██╔██╗ ██╔═══╝ ██║   ██║██╔══██╗   ██║   ██╔══╝  ██╔══██╗
╚██████╗██║  ██║██║  ██║   ██║       ███████╗██╔╝ ██╗██║     ╚██████╔╝██║  ██║   ██║   ███████╗██║  ██║
 ╚═════╝╚═╝  ╚═╝╚═╝  ╚═╝   ╚═╝       ╚══════╝╚═╝  ╚═╝╚═╝      ╚═════╝ ╚═╝  ╚═╝   ╚═╝   ╚══════╝╚═╝  ╚═╝

         WhatsApp Chat Exporter: A customizable Android and iOS/iPadOS WhatsApp database parser
{f"Version: {__version__}".center(104)}
========================================================================================================"""


# Third-party notices file bundled into Nuitka standalone binaries.
LICENSES_FILENAME = "THIRD-PARTY-NOTICES.txt"

_DECODE_UTF8_REPLACE = partial(bytes.decode, encoding="utf-8", errors="replace")

# Media subdirectories to copy when --create-separated-media is enabled.
# Unreferenced files in the original tree are ignored
SEPARATED_MEDIA_FOLDERS_ANDROID = ("separated", "thumbnails", "vCards")
SEPARATED_MEDIA_FOLDERS_IOS = (
    "separated", os.path.join("Media", "Profile"), os.path.join("Message", "vCards")
)


def setup_argument_parser() -> ArgumentParser:
    """Set up and return the argument parser with all options."""
    parser = ArgumentParser(
        description='A customizable Android and iOS/iPadOS WhatsApp database parser that '
        'will give you the history of your WhatsApp conversations in HTML '
        'and JSON. Android Backup Crypt12, Crypt14 and Crypt15 supported.',
        epilog=f'WhatsApp Chat Exporter: {__version__} Licensed with MIT. See '
        'https://wts.knugi.dev/docs?dest=osl for all open source licenses.'
    )

    # General options
    parser.add_argument(
        "--debug", dest="debug", default=False, action='store_true',
        help="Enable debug mode"
    )
    # Device type arguments
    device_group = parser.add_argument_group('Device Type')
    device_group.add_argument(
        '-a', '--android', dest='android', default=False, action='store_true',
        help="Define the target as Android"
    )
    device_group.add_argument(
        '-i', '--ios', dest='ios', default=False, action='store_true',
        help="Define the target as iPhone/iPad"
    )
    device_group.add_argument(
        "-e", "--exported", dest="exported", default=None,
        help="Define the target as exported chat file and specify the path to the file"
    )

    # Input file paths
    input_group = parser.add_argument_group('Input Files')
    input_group.add_argument(
        "-w", "--wa", dest="wa", default=None,
        help="Path to the contact database file (default: wa.db/ContactsV2.sqlite)"
    )
    input_group.add_argument(
        "-m", "--media", dest="media", default=None,
        help="Path to the WhatsApp media folder. For Android, the folder that holds Media "
             "(default: WhatsApp). For iOS, the app group folder that holds Message and Media "
             "(default: AppDomainGroup-group.net.whatsapp.WhatsApp.shared, or "
             "AppDomainGroup-group.net.whatsapp.WhatsAppSMB.shared with --business)"
    )
    input_group.add_argument(
        "-b", "--backup", dest="backup", default=None,
        help="Path to Android (must be used together with -k)/iOS WhatsApp backup"
    )
    input_group.add_argument(
        "-d", "--db", dest="db", default=None,
        help="Path to database file (default: msgstore.db/7c7fba66680ef796b916b067077cc246adacf01d)"
    )
    input_group.add_argument(
        "-k", "--key", dest="key", default=None, nargs='?',
        help="Path to key file. If this option is set for crypt15 backup but nothing is specified, you will be prompted to enter the key."
    )
    input_group.add_argument(
        "--call-db", dest="call_db_ios", nargs='?', default=None, type=str,
        const="1b432994e958845fffe8e2f190f26d1511534088",
        help="Path to call database (default: 1b432994e958845fffe8e2f190f26d1511534088) iOS only"
    )
    input_group.add_argument(
        "--wab", "--wa-backup", dest="wab", default=None,
        help="Path to contact database in crypt15 format"
    )

    # Output options
    output_group = parser.add_argument_group('Output Options')
    output_group.add_argument(
        "-o", "--output", dest="output", default="result",
        help="Output to specific directory (default: result)"
    )
    output_group.add_argument(
        '-j', '--json', dest='json', nargs='?', default=None, type=str, const="result.json",
        help="Save the result to a single JSON file (default if present: result.json)"
    )
    output_group.add_argument(
        "--txt", dest="text_format", nargs='?', default=None, type=str, const="result",
        help="Export chats in text format similar to what WhatsApp officially provided (default if present: result/)"
    )
    output_group.add_argument(
        "--no-html", dest="no_html", default=False, action='store_true',
        help="Do not output html files"
    )
    output_group.add_argument(
        "--size", "--output-size", "--split", dest="size", nargs='?', const="0", default=None,
        help="Maximum (rough) size of a single output file in bytes, 0 for auto"
    )

    # JSON formatting options
    json_group = parser.add_argument_group('JSON Options')
    json_group.add_argument(
        '--avoid-encoding-json', dest='avoid_encoding_json', default=False, action='store_true',
        help="Don't encode non-ascii characters in the output JSON files"
    )
    json_group.add_argument(
        '--pretty-print-json', dest='pretty_print_json', default=None, nargs='?', const=2, type=int,
        help="Pretty print the output JSON."
    )
    json_group.add_argument(
        "--tg", "--telegram", dest="telegram", default=False, action='store_true',
        help="Output the JSON in a format compatible with Telegram export (implies --per-chat)"
    )
    json_group.add_argument(
        "--per-chat", dest="json_per_chat", default=False, action='store_true',
        help="Output the JSON file per chat"
    )
    json_group.add_argument(
        "--import", dest="import_json", default=False, action='store_true',
        help="Import JSON file and convert to HTML output"
    )

    # HTML options
    html_group = parser.add_argument_group('HTML Options')
    html_group.add_argument(
        "-t", "--template", dest="template", default=None,
        help="Path to custom HTML template"
    )
    html_group.add_argument(
        "--embedded", dest="embedded", default=False, action='store_true',
        help=SUPPRESS or "Embed media into HTML file (not yet implemented)"
    )
    html_group.add_argument(
        "--offline", dest="offline", default=None,
        help="Relative path to offline static files"
    )
    html_group.add_argument(
        "--embed-css", dest="embed_css", default=False, action='store_true',
        help="Embed the Tailwind runtime directly in each HTML file"
    )
    html_group.add_argument(
        "--no-avatar", dest="no_avatar", default=False, action='store_true',
        help="Do not render avatar in HTML output"
    )
    html_group.add_argument(
        "--old-theme", dest="telegram_theme", default=False, action='store_true',
        help="Use the old Telegram-alike theme (Deprecated)"
    )
    html_group.add_argument(
        "--headline", dest="headline", default="Chat history with ??",
        help="The custom headline for the HTML output. Use '??' as a placeholder for the chat name"
    )
    html_group.add_argument(
        "--rendering-worker", dest="rendering_worker", default=None, type=int, metavar="N",
        help=(
            "Maximum worker processes for HTML rendering. "
            "Use 0 for sequential rendering (default: automatic)."
        )
    )

    # Media handling
    media_group = parser.add_argument_group('Media Handling')
    media_group.add_argument(
        "-c", "--move-media", dest="move_media", default=False, action='store_true',
        help="Move the media directory to output directory instead of copying it"
    )
    media_group.add_argument(
        "--no-copy", dest="no_copy", default=False, action='store_true',
        help="Do not copy media into the output directory after export"
    )
    media_group.add_argument(
        "--create-separated-media", dest="separate_media", default=False, action='store_true',
        help="Create a copy of the media seperated per chat in <MEDIA>/separated/ directory"
    )

    # Media Timestamp Options
    timestamp_group = parser.add_argument_group('Media Timestamp Options')
    timestamp_group.add_argument(
        "--embed-exif", dest="embed_exif", default=False, action='store_true',
        help="Embed message timestamp in EXIF data of media files (requires piexif/Pillow)"
    )
    timestamp_group.add_argument(
        "--rename-media", dest="rename_media", default=False, action='store_true',
        help="Rename media files with timestamp prefix (YYYY-MM-DD_HH-MM-SS_filename)"
    )

    # Filtering options
    filter_group = parser.add_argument_group('Filtering Options')
    filter_group.add_argument(
        "--time-offset", dest="timezone_offset", default=0, type=int, choices=range(-12, 15),
        metavar="{-12 to 14}", help="Offset in hours (-12 to 14) for time displayed in the output. Defaults to the local time zone"
    )
    filter_group.add_argument(
        "--date", dest="filter_date", default=None, metavar="DATE",
        help="The date filter in specific format (inclusive)"
    )
    filter_group.add_argument(
        "--date-format", dest="filter_date_format", default="%Y-%m-%d %H:%M", metavar="FORMAT",
        help="The date format for the date filter"
    )
    filter_group.add_argument(
        "--include", dest="filter_chat_include", nargs='*', metavar=FilterType.PHONE_NUMBER,
        help="Include chats that match the supplied phone number"
    )
    filter_group.add_argument(
        "--exclude", dest="filter_chat_exclude", nargs='*', metavar=FilterType.PHONE_NUMBER,
        help="Exclude chats that match the supplied phone number"
    )
    filter_group.add_argument(
        "--include-chat", dest="filter_chat_include_chat", nargs='*', metavar=FilterType.GROUP_NAME,
        help=("Include group chats whose name matches the supplied name. "
              "Group identifiers can be filtered with --include instead")
    )
    filter_group.add_argument(
        "--exclude-chat", dest="filter_chat_exclude_chat", nargs='*', metavar=FilterType.GROUP_NAME,
        help=("Exclude group chats whose name matches the supplied name. "
              "Group identifiers can be filtered with --exclude instead")
    )
    filter_group.add_argument(
        "--dont-filter-empty", dest="filter_empty", default=True, action='store_false',
        help=("By default, the exporter will not render chats with no valid message. "
              "Setting this flag will cause the exporter to render those. "
              "This is useful if chat(s) are missing from the output")
    )

    # Contact enrichment
    contact_group = parser.add_argument_group('Contact Enrichment')
    contact_group.add_argument(
        "--enrich-from-vcards", dest="enrich_from_vcards", default=None,
        help="Path to an exported vcf file from Google contacts export. Add names missing from WhatsApp's default database"
    )
    contact_group.add_argument(
        "--default-country-code", dest="default_country_code", default=None,
        help="Use with --enrich-from-vcards. When numbers in the vcf file does not have a country code, this will be used. 1 is for US, 66 for Thailand etc. Most likely use the number of your own country"
    )

    # Incremental merging
    inc_merging_group = parser.add_argument_group('Incremental Merging')
    inc_merging_group.add_argument(
        "--incremental-merge",
        dest="incremental_merge",
        default=False,
        action='store_true',
        help=("Performs an incremental merge of two exports. "
              "Requires setting both --source-dir and --target-dir. "
              "The chats (JSON files only) and media from the source directory will be merged into the target directory. "
              "No chat messages or media will be deleted from the target directory; only new chat messages and media will be added to it. "
              "This enables chat messages and media to be deleted from the device to free up space, while ensuring they are preserved in the exported backups."
              )
    )
    inc_merging_group.add_argument(
        "--source-dir",
        dest="source_dir",
        default=None,
        help="Sets the source directory. Used for performing incremental merges."
    )
    inc_merging_group.add_argument(
        "--target-dir",
        dest="target_dir",
        default=None,
        help="Sets the target directory. Used for performing incremental merges."
    )

    # Miscellaneous
    misc_group = parser.add_argument_group('Miscellaneous')
    misc_group.add_argument(
        "-s", "--showkey", dest="showkey", default=False, action='store_true',
        help="Show the HEX key used to decrypt the database"
    )
    misc_group.add_argument(
        "--check-update", dest="check_update", default=False, action='store_true',
        help="Check for updates (require Internet access)"
    )
    misc_group.add_argument(
        "--check-update-pre", dest="check_update_pre", default=False, action='store_true',
        help="Check for updates including pre-releases (require Internet access)"
    )
    misc_group.add_argument(
        "--assume-first-as-me", dest="assume_first_as_me", default=False, action='store_true',
        help="Assume the first message in a chat as sent by me (must be used together with -e)"
    )
    misc_group.add_argument(
        "--ios-timestamp-parsers", dest="ios_timestamp_parsers", default=None,
        metavar="FORMAT",
        help="datetime.strptime format for iOS timestamps in exported chats (exported chat, -e, only)"
    )
    misc_group.add_argument(
        "--business", dest="business", default=False, action='store_true',
        help="Use Whatsapp Business default files (iOS only)"
    )
    misc_group.add_argument(
        "--decrypt-chunk-size", dest="decrypt_chunk_size", default=1 * 1024 * 1024, type=int,
        help="Specify the chunk size for decrypting iOS backup, which may affect the decryption speed."
    )
    misc_group.add_argument(
        "--max-bruteforce-worker", dest="max_bruteforce_worker", default=4, type=int,
        help="Specify the maximum number of worker for bruteforce decryption."
    )
    misc_group.add_argument(
        "--skip-common-offsets", dest="skip_common_offsets", default=False, action='store_true',
        help="Skip common Crypt14 offsets and attempt brute-force offset detection directly"
    )
    misc_group.add_argument(
        "--licenses", dest="licenses", default=False, action='store_true',
        help="Print the bundled third-party license notices (Nuitka standalone binary only)"
    )
    misc_group.add_argument(
        "--no-banner", dest="no_banner", default=False, action='store_true',
        help="Do not show the banner"
    )
    misc_group.add_argument(
        "--fix-dot-files", dest="fix_dot_files", default=False, action='store_true',
        help="Fix files with a dot at the end of their name (allowing the outputs be stored in FAT filesystems)"
    )

    return parser


def is_nuitka_compiled() -> bool:
    """Return whether the current code is running as a Nuitka-compiled binary."""
    return "__compiled__" in globals()


def print_licenses() -> int:
    """Print the third-party license notices bundled with the Nuitka binary."""
    module_dir = os.path.dirname(os.path.abspath(__file__))
    candidates = (
        os.path.join(module_dir, LICENSES_FILENAME),
        os.path.join(os.path.dirname(module_dir), LICENSES_FILENAME),
        os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), LICENSES_FILENAME),
    )

    for candidate in candidates:
        if os.path.isfile(candidate):
            with open(candidate, encoding="utf-8") as licenses_file:
                sys.stdout.reconfigure(errors="backslashreplace")
                sys.stdout.write(licenses_file.read())
            return 0

    logging.error(
        f"{LICENSES_FILENAME} was not found in the standalone binary. "
        "See https://wts.knugi.dev/docs?dest=osl for the license notices."
    )
    return 1


def validate_args(parser: ArgumentParser, args) -> None:
    """Validate command line arguments and modify them if needed."""
    # Basic validation checks
    if args.android and args.ios and args.exported and args.import_json:
        parser.error("You must define only one device type.")
    if not args.android and not args.ios and not args.exported and not args.import_json:
        parser.error("You must define the device type.")
    if args.no_html and not args.json and not args.text_format:
        parser.error(
            "You must either specify a JSON output file, text file output directory or enable HTML output.")
    if args.import_json and (args.android or args.ios or args.exported or args.no_html):
        parser.error(
            "You can only use --import with -j and without --no-html, -a, -i, -e.")
    elif args.import_json and not os.path.isfile(args.json):
        parser.error("JSON file not found.")
    if args.incremental_merge and (args.source_dir is None or args.target_dir is None):
        parser.error(
            "You must specify both --source-dir and --target-dir for incremental merge.")
    if args.android and args.business:
        parser.error("WhatsApp Business is only available on iOS for now.")
    if "??" not in args.headline:
        parser.error("--headline must contain '??' for replacement.")
    if args.wa and os.path.isdir(args.wa):
        parser.error(
            "--wa takes the path to the database file, "
            f"not its folder: {os.path.abspath(args.wa)}"
        )
    if args.media and os.path.isfile(args.media):
        parser.error(
            "--media (-m) takes the path to the media folder, "
            f"not a file: {os.path.abspath(args.media)}"
        )
    if (args.backup is not None) != (args.key is not None):
        parser.error(
            f"You must specify the backup file with -b and a key with -k")

    # JSON validation
    if args.json_per_chat and args.json and (
        (args.json.endswith(".json") and os.path.isfile(args.json)) or
        (not args.json.endswith(".json") and os.path.isfile(args.json))
    ):
        parser.error(
            "When --per-chat is enabled, the destination of --json must be a directory.")

    # vCards validation
    if args.enrich_from_vcards is not None and args.default_country_code is None:
        parser.error(
            "When --enrich-from-vcards is provided, you must also set --default-country-code")

    # Size validation and conversion
    if args.size is not None:
        try:
            args.size = readable_to_bytes(args.size)
        except ValueError:
            parser.error(
                "The value for --split must be pure bytes or use a proper unit (e.g., 1048576 or 1MB)"
            )

    # Date filter validation and processing
    if args.filter_date is not None:
        process_date_filter(parser, args)

    # Crypt15 key validation
    if args.key is None and args.backup is not None and args.backup.endswith("crypt15"):
        args.key = getpass("Enter your encryption key: ")

    # Theme validation
    if args.telegram_theme:
        logging.warning(
            "The old Telegram-alike theme is deprecated and will be removed in future versions.\n"
            "Please consider using the default theme or creating a custom template."
        )
        args.template = "whatsapp_old.html"

    # Chat filter validation
    include_filter_used = args.filter_chat_include is not None or args.filter_chat_include_chat is not None
    exclude_filter_used = args.filter_chat_exclude is not None or args.filter_chat_exclude_chat is not None
    if include_filter_used and exclude_filter_used:
        parser.error(
            "Chat inclusion and exclusion filters cannot be used together.")

    validate_chat_filters(parser, args.filter_chat_include)
    validate_chat_filters(parser, args.filter_chat_exclude)
    validate_chat_filters(parser, args.filter_chat_include_chat, FilterType.GROUP_NAME)
    validate_chat_filters(parser, args.filter_chat_exclude_chat, FilterType.GROUP_NAME)

    # EXIF dependency validation
    if args.embed_exif:
        try:
            import piexif
            from PIL import Image
        except ImportError:
            parser.error(
                "--embed-exif requires piexif and Pillow. "
                "Install with: pip install whatsapp-chat-exporter[media_timestamp]"
            )


def validate_chat_filters(
    parser: ArgumentParser,
    chat_filter: list[str] | None,
    filter_type: FilterType = FilterType.PHONE_NUMBER,
) -> None:
    """Validate chat filters to ensure they contain only valid identifiers."""
    if chat_filter is not None:
        for chat in chat_filter:
            if filter_type is FilterType.PHONE_NUMBER:
                valid = chat.isnumeric()
            else:
                # non-empty string for group names
                valid = bool(chat.strip())
            if not valid:
                parser.error(
                    f"Enter a {filter_type} in the chat filter. See https://wts.knugi.dev/docs?dest=chat")


def process_date_filter(parser: ArgumentParser, args) -> None:
    """Process and validate date filter arguments."""
    if " - " in args.filter_date:
        start, end = args.filter_date.split(" - ")
        start = int(datetime.strptime(
            start, args.filter_date_format).timestamp())
        end = int(datetime.strptime(end, args.filter_date_format).timestamp())

        if start < 1009843200 or end < 1009843200:
            parser.error("WhatsApp was first released in 2009...")
        if start > end:
            parser.error(
                "The start date cannot be a moment after the end date.")

        if args.android:
            args.filter_date = f"BETWEEN {start}000 AND {end}000"
        elif args.ios:
            args.filter_date = f"BETWEEN {start - APPLE_TIME} AND {end - APPLE_TIME}"
    else:
        process_single_date_filter(parser, args)


def process_single_date_filter(parser: ArgumentParser, args) -> None:
    """Process single date comparison filters."""
    if len(args.filter_date) < 3:
        parser.error(
            "Unsupported date format. See https://wts.knugi.dev/docs?dest=date")

    _timestamp = int(datetime.strptime(
        args.filter_date[2:], args.filter_date_format).timestamp())

    if _timestamp < 1009843200:
        parser.error("WhatsApp was first released in 2009...")

    if args.filter_date[:2] == "> ":
        if args.android:
            args.filter_date = f">= {_timestamp}000"
        elif args.ios:
            args.filter_date = f">= {_timestamp - APPLE_TIME}"
    elif args.filter_date[:2] == "< ":
        if args.android:
            args.filter_date = f"<= {_timestamp}000"
        elif args.ios:
            args.filter_date = f"<= {_timestamp - APPLE_TIME}"
    else:
        parser.error(
            "Unsupported date format. See https://wts.knugi.dev/docs?dest=date")


def setup_contact_store(args) -> ContactsFromVCards | None:
    """Set up and return a contact store if needed."""
    if args.enrich_from_vcards is not None:
        contact_store = ContactsFromVCards()
        contact_store.load_vcf_file(
            args.enrich_from_vcards, args.default_country_code)
        return contact_store
    return None


def decrypt_android_backup(args) -> int:
    """Decrypt Android backup files and return error code."""
    logging.info(f"Decryption key specified, decrypting WhatsApp backup...")

    # Determine crypt type
    if "crypt12" in args.backup:
        crypt = Crypt.CRYPT12
    elif "crypt14" in args.backup:
        crypt = Crypt.CRYPT14
    elif "crypt15" in args.backup:
        crypt = Crypt.CRYPT15
    else:
        return 3

    # Get key: a key file, or the 64-digit hex key (spaces allowed)
    keyfile_stream = False
    hex_key = args.key.replace(" ", "")
    if os.path.isfile(args.key):
        key = open(args.key, "rb")
        keyfile_stream = True
    elif len(hex_key) == 64 and all(char in string.hexdigits for char in hex_key):
        key = bytes.fromhex(hex_key)
    else:
        return 4

    # Read backup
    db = open(args.backup, "rb").read()

    # Process WAB if provided
    error_wa = 0
    if args.wab:
        wab = open(args.wab, "rb").read()
        error_wa = android_crypt.decrypt_backup(
            wab,
            key,
            args.wa,
            crypt,
            args.showkey,
            DbType.CONTACT,
            keyfile_stream=keyfile_stream,
            max_worker=args.max_bruteforce_worker,
            skip_common_offsets=getattr(args, "skip_common_offsets", False),
        )
        if isinstance(key, io.IOBase):
            key.seek(0)

    # Decrypt message database
    error_message = android_crypt.decrypt_backup(
        db,
        key,
        args.db,
        crypt,
        args.showkey,
        DbType.MESSAGE,
        keyfile_stream=keyfile_stream,
        max_worker=args.max_bruteforce_worker,
        skip_common_offsets=getattr(args, "skip_common_offsets", False),
    )

    # Handle errors
    if error_wa != 0:
        return error_wa
    return error_message


def handle_decrypt_error(error: int) -> None:
    """Handle decryption errors with appropriate messages."""
    match error:
        case 1:
            logging.error(
                "Dependencies of decrypt_backup and/or extract_encrypted_key"
                " are not present. For details, see README.md."
            )
            exit(3)
        case 2:
            logging.error(
                "Failed when decompressing the decrypted backup. "
                "Possibly incorrect offsets used in decryption."
            )
            exit(4)
        case 3:
            logging.error(
                "Unknown backup format. The backup file must be crypt12, "
                "crypt14 or crypt15."
            )
            exit(2)
        case 4:
            logging.error(
                "The key specified is neither a 64-digit hexadecimal key "
                "nor an existing key file. Please check it for typos."
            )
            exit(3)
        case _:
            logging.error("Unknown error occurred.")
            exit(5)


def process_contacts(args, data: ChatCollection, wa_default: bool) -> None:
    """Process contacts from the database."""
    contact_db = args.wa if args.wa else "wa.db" if args.android else "ContactsV2.sqlite"

    if os.path.isfile(contact_db):
        with sqlite3.connect(contact_db) as db:
            db.row_factory = sqlite3.Row
            db.text_factory = _DECODE_UTF8_REPLACE
            if args.android:
                android_handler.contacts(db, data, args.enrich_from_vcards)
            else:
                ios_handler.contacts(db, data)
    elif not wa_default:
        logging.warning(
            "Contact database not found, so some contact names "
            f"may be missing: {os.path.abspath(contact_db)}"
        )


def process_messages(args, data: ChatCollection) -> None:
    """Process messages, media and vcards from the database."""
    msg_db = args.db if args.db else "msgstore.db" if args.android else args.identifiers.MESSAGE

    if not os.path.isfile(msg_db):
        logging.error(
            "The message database does not exist. You may specify the path "
            "to database file with option -d or check your provided path."
        )
        exit(6)

    timing = Timing(args.timezone_offset or None)

    with sqlite3.connect(msg_db) as db:
        db.row_factory = sqlite3.Row
        db.text_factory = _DECODE_UTF8_REPLACE

        filter_chat = build_chat_filter(db, args)

        # Process messages
        if args.android:
            message_handler = android_handler
            jid_map_exists = check_jid_map(db)
            data.set_system("jid_map_exists", jid_map_exists)
            data.set_system("lid_map", get_lid_map(db, jid_map_exists))
            data.set_system(
                "message_mentions_sql",
                get_message_mentions_selection(jid_map_exists),
            )
            data.set_system("reaction_sql", get_reactions_selection(jid_map_exists))
            data.set_system("transcription_selection",
                            get_transcription_selection(db))
            data.set_system("media_caption_selection",
                            get_media_caption_selection(db))
            data.set_system("call_log_sql", get_call_log_selection(db))
        else:
            message_handler = ios_handler
            # Load own identity for mentions
            own_identity = _load_own_identity(args.media)
            if not own_identity.own_users:
                own_identity.own_users = _infer_own_users_from_db(db)
            data.set_system("own_identity", own_identity)

        message_handler.messages(
            db, data, args.media, timing, args.filter_date,
            filter_chat, args.filter_empty
        )

        # Process media
        message_handler.media(
            db, data, args.media, args.filter_date,
            filter_chat, args.filter_empty, args.separate_media, args.fix_dot_files,
            args.embed_exif, args.rename_media, timing
        )

        # Process vcards
        message_handler.vcard(
            db, data, args.media, args.filter_date,
            filter_chat, args.filter_empty
        )

        # Process polls
        message_handler.polls(
            db, data, args.filter_date,
            filter_chat, args.filter_empty
        )

        # Process calls
        process_calls(args, db, data, filter_chat, timing, args.filter_date)


def process_calls(args, db, data: ChatCollection, filter_chat, timing, filter_date) -> None:
    """Process call history if available."""
    if args.android:
        android_handler.calls(db, data, timing, filter_chat, filter_date)
    elif args.ios and args.call_db_ios is not None:
        with sqlite3.connect(args.call_db_ios) as cdb:
            cdb.row_factory = sqlite3.Row
            cdb.text_factory = _DECODE_UTF8_REPLACE
            ios_handler.calls(cdb, data, timing, filter_chat, filter_date)


def _same_directory(a, b) -> bool:
    """True if a and b are the same existing directory."""
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def handle_media_directory(args) -> None:
    """Handle media directory copying or moving."""
    if args.no_copy and not args.move_media:
        logging.info("Skipping media copy to output directory (--no-copy)")
        return

    if os.path.isdir(args.media):
        media_destination = args.media
        if os.path.isabs(media_destination):
            media_destination = os.path.basename(os.path.normpath(media_destination))
        media_path = os.path.join(args.output, media_destination)

        if args.move_media:
            # --move-media moves the complete folder, even in separated mode
            if os.path.isdir(media_path):
                logging.info(
                    "WhatsApp directory already exists in output directory. Skipping...")
            else:
                try:
                    logging.info(f"Moving media directory...",
                                 extra={"clear": True})
                    shutil.move(args.media, f"{args.output}/")
                    logging.info(
                        f"Media directory has been moved to the output directory")
                except PermissionError:
                    logging.warning("Cannot remove original WhatsApp directory. "
                                    "Perhaps the directory is opened?")
        elif getattr(args, "separate_media", False) and _same_directory(args.media, media_path):
            # The media directory is already the one in the output directory (for example
            # -m WhatsApp -o .): the generated folders are in place, copying them onto
            # themselves would fail with "are the same file".
            logging.info(
                "Media directory is already in the output directory. Skipping...")
        elif getattr(args, "separate_media", False):
            # Use getattr for partial test namespaces. In separated mode, only
            # copy the referenced generated folders (overwriting stale ones)
            # instead of duplicating the entire media tree.
            logging.info(f"Copying generated media folders...",
                         extra={"clear": True})
            folders = (SEPARATED_MEDIA_FOLDERS_IOS
                       if getattr(args, "ios", False)
                       else SEPARATED_MEDIA_FOLDERS_ANDROID)
            for folder in folders:
                source = os.path.join(args.media, folder)
                if os.path.isdir(source):
                    shutil.copytree(
                        source, os.path.join(media_path, folder),
                        dirs_exist_ok=True
                    )
                else:
                    logging.info(f"No {folder} folder in the media directory, skipping")
            logging.info(
                f"Generated media folders have been copied to the output directory")
        elif os.path.isdir(media_path):
            logging.info(
                f"WhatsApp directory already exists in output directory. Skipping...")
        else:
            logging.info(f"Copying media directory...",
                         extra={"clear": True})
            shutil.copytree(args.media, media_path)
            logging.info(
                f"Media directory has been copied to the output directory")


def create_output_files(args, data: ChatCollection) -> None:
    """Create output files in the specified formats."""
    # Create HTML files if requested
    if not args.no_html:
        android_handler.create_html(
            data,
            args.output,
            args.template,
            args.embedded,
            args.offline,
            args.size,
            args.no_avatar,
            args.telegram_theme,
            args.headline,
            args.embed_css,
            max_workers=args.rendering_worker,
        )

    # Create text files if requested
    if args.text_format:
        logging.info(f"Writing text file...")
        android_handler.create_txt(data, args.text_format)

    # Create JSON files if requested
    if args.json and not args.import_json:
        export_json(args, data)


def export_json(args, data: ChatCollection) -> None:
    """Export data to JSON format."""
    # TODO: remove all non-target chats from data if filtering is applied?
    # Convert ChatStore objects to JSON
    if isinstance(data.get(next(iter(data), None)), ChatStore):
        data = {jik: chat.to_json() for jik, chat in data.items()}

    # Export as a single file or per chat
    if not args.json_per_chat and not args.telegram:
        export_single_json(args, data)
    else:
        export_multiple_json(args, data)


def export_single_json(args, data: dict) -> None:
    """Export data to a single JSON file."""
    json_file = args.json
    if not os.path.isabs(json_file):
        json_file = os.path.join(args.output, json_file)

    with open(json_file, "w", encoding="utf-8") as f:
        json_data = json.dumps(
            data,
            ensure_ascii=not args.avoid_encoding_json,
            indent=args.pretty_print_json
        )
        logging.info(f"Writing JSON file...", extra={"clear": True})
        f.write(json_data)
    logging.info(f"JSON file saved...({bytes_to_readable(len(json_data))})")


def _get_unique_json_name(contact, jik, used_names):
    """Return a per-chat JSON file name that no other chat in this export uses.

    The check runs on the sanitized name, because different chat names can
    sanitize to the same file name. A colliding chat is told apart by its
    chat id, so its file name does not depend on the export order.
    """
    name = safe_name(contact)
    if name.casefold() in used_names:
        name = safe_name(f"{contact}-{jik}")

    base_name = name
    counter = 2
    while name.casefold() in used_names:
        name = f"{base_name}_{counter}"
        counter += 1

    used_names.add(name.casefold())
    return name


def export_multiple_json(args, data: dict) -> None:
    """Export data to multiple JSON files, one per chat."""
    # Adjust output path if needed
    json_path = args.json[:-5] if args.json.endswith(".json") else args.json
    if not os.path.isabs(json_path):
        json_path = os.path.join(args.output, json_path)

    # Create directory if it doesn't exist
    if not os.path.isdir(json_path):
        os.makedirs(json_path, exist_ok=True)

    # Export each chat
    total = len(data.keys())
    used_file_names = set()
    with tqdm(total=total, desc="Generating JSON files", unit="file", leave=False) as pbar:
        for jik in data.keys():
            if data[jik]["name"] is not None:
                contact = data[jik]["name"].replace('/', '')
            else:
                contact = jik.replace('+', '')

            if args.telegram:
                messages = telegram_json_format(
                    jik, data[jik], args.timezone_offset)
            else:
                messages = {jik: data[jik]}
            file_name = _get_unique_json_name(contact, jik, used_file_names)
            with open(f"{json_path}/{file_name}.json", "w", encoding="utf-8") as f:
                file_content = json.dumps(
                    messages,
                    ensure_ascii=not args.avoid_encoding_json,
                    indent=args.pretty_print_json
                )
                f.write(file_content)
                pbar.update(1)
        total_time = pbar.format_dict['elapsed']
    logging.info(
        f"Generated {total} JSON files in {convert_time_unit(total_time)}")


def process_exported_chat(args, data: ChatCollection) -> None:
    """Process an exported chat file."""
    exported_handler.messages(
        args.exported,
        data,
        args.assume_first_as_me,
        ios_timestamp_parsers=args.ios_timestamp_parsers,
    )

    if not args.no_html:
        android_handler.create_html(
            data,
            args.output,
            args.template,
            args.embedded,
            args.offline,
            args.size,
            args.no_avatar,
            args.telegram_theme,
            args.headline,
            args.embed_css,
            max_workers=args.rendering_worker,
        )

    # Copy files to output directory
    for file in glob.glob(r'*.*'):
        shutil.copy(file, args.output)


class ClearLineFilter(logging.Filter):
    def filter(self, record):
        is_clear = getattr(record, "clear", False)
        # Always clear from cursor to end of line on console
        # in case the previous line ended with \r
        record.prefix = "\x1b[K"
        record.line_end = "\r" if is_clear else "\n"
        return True


def setup_logging(level):
    log_handler_stdout = logging.StreamHandler()
    log_handler_stdout.terminator = ""
    log_handler_stdout.addFilter(ClearLineFilter())
    log_handler_stdout.setFormatter(
        logging.Formatter("%(prefix)s[%(levelname)s] %(message)s%(line_end)s")
    )
    log_handler_stdout.set_name("console")

    handlers = [log_handler_stdout]

    if level == logging.DEBUG:
        timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        log_handler_file = logging.FileHandler(
            f"wtsexporter-debug-{timestamp}.log", mode="w", encoding="utf-8")
        # Keep standard newlines and clean formatting in the debug file
        log_handler_file.setFormatter(
            logging.Formatter("[%(levelname)s] %(message)s")
        )
        handlers.append(log_handler_file)

    logging.basicConfig(level=level, handlers=handlers)



def main():
    """Main function to run the WhatsApp Chat Exporter."""
    # Set up and parse arguments
    parser = setup_argument_parser()
    args = parser.parse_args()

    # License notices are only embedded in the Nuitka-compiled standalone binary.
    if args.licenses:
        if not is_nuitka_compiled():
            parser.error(
                "--licenses is only available in the Nuitka-compiled standalone binary. "
                "See https://wts.knugi.dev/docs?dest=osl for the license notices."
            )
        exit(print_licenses())

    # Print banner if not suppressed
    if not args.no_banner:
        try:
            print(WTSEXPORTER_BANNER)
        except UnicodeEncodeError:
            print(f"WhatsApp Chat Exporter {__version__}")

    if args.debug:
        setup_logging(logging.DEBUG)
        logging.debug("Debug mode enabled.")
        for handler in logging.getLogger().handlers:
            if handler.name == "console":
                handler.setLevel(logging.INFO)
    else:
        setup_logging(logging.INFO)

    # Check for updates
    if args.check_update or args.check_update_pre:
        exit(check_update(args.check_update_pre))

    # Validate arguments
    validate_args(parser, args)

    # Create output directory if it doesn't exist
    os.makedirs(args.output, exist_ok=True)

    # Initialize data collection
    data = ChatCollection()

    # Set up contact store for vCard enrichment if needed
    contact_store = setup_contact_store(args)

    if args.import_json:
        # Import from JSON
        import_from_json(args.json, data)
        android_handler.create_html(
            data,
            args.output,
            args.template,
            args.embedded,
            args.offline,
            args.size,
            args.no_avatar,
            args.telegram_theme,
            args.headline,
            args.embed_css,
            max_workers=args.rendering_worker,
        )
    elif args.exported:
        # Process exported chat
        process_exported_chat(args, data)
    else:
        # Process Android or iOS data
        wa_default = media_default = False
        if args.android:
            # Set default media path if not provided
            if args.media is None:
                args.media = "WhatsApp"
                media_default = True

            # Set default DB paths if not provided
            if args.db is None:
                args.db = "msgstore.db"
            if args.wa is None:
                args.wa = "wa.db"
                wa_default = True

            # Decrypt backup if needed
            if args.key is not None:
                error = decrypt_android_backup(args)
                if error != 0:
                    handle_decrypt_error(error)
        elif args.ios:
            # Set up identifiers based on business flag
            if args.business:
                from Whatsapp_Chat_Exporter.utility import WhatsAppBusinessIdentifier as identifiers
            else:
                from Whatsapp_Chat_Exporter.utility import WhatsAppIdentifier as identifiers
            args.identifiers = identifiers

            # Set default media path if not provided
            if args.media is None:
                args.media = identifiers.DOMAIN
                media_default = True

            # Extract media from backup if needed
            if args.backup is not None:
                if ios_crypt.is_e2e_backup(args.backup):
                    if args.key is None:
                        args.key = getpass("Enter your encryption key: ")
                    media_dir = None if os.path.isdir(args.media) else args.media
                    if media_dir is None:
                        logging.info(f"WhatsApp directory already exists, skipping media extraction.")
                    ios_crypt.decrypt_e2e_backup(args.backup, args.key, identifiers, media_dir)
                elif not os.path.isdir(args.media):
                    ios_media_handler.extract_media(
                        args.backup, identifiers, args.decrypt_chunk_size)
                else:
                    logging.info(
                        f"WhatsApp directory already exists, skipping WhatsApp file extraction.")

            # Set default DB paths if not provided
            if args.db is None:
                args.db = identifiers.MESSAGE
            if args.wa is None:
                args.wa = "ContactsV2.sqlite"
                wa_default = True

        if args.incremental_merge:
            incremental_merge(
                args.source_dir,
                args.target_dir,
                args.media,
                args.pretty_print_json,
                args.avoid_encoding_json
            )
            logging.info(f"Incremental merge completed successfully.")
        else:
            if not media_default:
                validate_media_folder(args.media, Device.ANDROID if args.android else Device.IOS)

            # Process contacts
            process_contacts(args, data, wa_default)

            # Enrich contacts from vCards if needed
            if args.android and contact_store and not contact_store.is_empty():
                contact_store.enrich_from_vcards(data)

            # Process messages, media, and calls
            process_messages(args, data)

            # Create output files
            create_output_files(args, data)

            # Handle media directory
            handle_media_directory(args)

        logging.info("Everything is done!")


if __name__ == "__main__":
    main()
