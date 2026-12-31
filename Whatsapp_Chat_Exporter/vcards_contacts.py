import logging
import quopri
from typing import TypedDict
from Whatsapp_Chat_Exporter.data_model import ChatStore
from Whatsapp_Chat_Exporter.utility import Device

# "(0)" right after an international country code, as in "+44 (0)20 7946 0958".
# That zero is only dialled within the country. The excluded codes have landline
# or mobile numbers that really start with 0: Italy and Vatican City (39),
# Ivory Coast (225), Burkina Faso (226), Benin (229), Congo (242),
# San Marino (378), satellite phones (881) and Tajikistan (992).
_PREFIX_CHARS = frozenset("+0123456789")
_BIDI_AND_SPACE = "\xa0\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069"
_EXCLUDED_CODES = {39, 225, 226, 229, 242, 378, 881, 992}
_NON_DIAL_CHARS = "".join(
    chr(c) for c in range(128) if chr(c) not in _PREFIX_CHARS
) + _BIDI_AND_SPACE
_CLEAN_TABLE = str.maketrans("", "", _NON_DIAL_CHARS)
_VALID_TRUNK_PREFIXES = frozenset(
    f"{intl}{cc}"
    for intl in ("+", "00")
    for cc in range(1, 1000)
    if cc not in _EXCLUDED_CODES
)


class ExportedContactNumbers(TypedDict):
    full_name: str
    numbers: list[str]


class ContactsFromVCards:
    def __init__(self) -> None:
        self.contact_mapping = []

    def is_empty(self):
        return self.contact_mapping == []

    def load_vcf_file(self, vcf_file_path: str, default_country_code: str):
        self.contact_mapping = read_vcards_file(
            vcf_file_path, default_country_code)

    def enrich_from_vcards(self, chats):
        for number, name in self.contact_mapping:
            # short number must be a bad contact, lets skip it
            if len(number) <= 5:
                continue
            chats_search = filter_chats_by_prefix(chats, number).values()
            if chats_search:
                for chat in chats_search:
                    if not hasattr(chat, 'name') or (hasattr(chat, 'name') and chat.name is None):
                        setattr(chat, 'name', name)
            else:
                chats.add_chat(number + "@s.whatsapp.net",
                               ChatStore(Device.ANDROID, name))


def decode_quoted_printable(value: str, charset: str) -> str:
    """Decode a vCard value that may be quoted-printable UTF-8."""
    try:
        bytes_val = quopri.decodestring(value)
        return bytes_val.decode(charset, errors="replace")
    except Exception:
        # Fallback: return the original value if decoding fails
        logging.warning(
            f"Failed to decode quoted-printable value: {value}, "
            f"charset: {charset}. Please report this issue."
        )
        return value


def _parse_vcard_line(line: str) -> tuple[str, dict[str, str], str] | None:
    """
    Parses a single vCard property line into its components:
    Property Name, Parameters (as a dict), and Value.

    Example: 'FN;CHARSET=UTF-8:John Doe' -> ('FN', {'CHARSET': 'UTF-8'}, 'John Doe')
    """
    # Find the first colon, which separates the property/parameters from the value.
    colon_index = line.find(':')
    if colon_index == -1:
        return None  # Invalid vCard line format

    prop_and_params = line[:colon_index].strip()
    value = line[colon_index + 1:].strip()

    # Split property name from parameters
    property_part, *params = prop_and_params.split(';')

    # We only care about property name for now, but the grouping mechanism may be
    # useful in the future if we want to associate multiple properties together.
    parts = property_part.split('.')
    _, property_name = parts if len(parts) == 2 else (None, parts[0])
    property_name = property_name.upper()

    parameters = {}
    for param in params:
        if '=' in param:
            key, val = param.split('=', 1)
            # Remove potential quotes from value
            parameters[key.upper()] = val.strip('"')

    return property_name, parameters, value


def _unfold_lines(entry: str) -> list[str]:
    """
    Split a vCard entry into lines and join folded ones.

    A line that starts with a space or a tab continues the previous line
    (RFC 6350, section 3.2). The line after a quoted-printable soft break ("=")
    is kept as it is.
    """
    if not any(seq in entry for seq in ("\n ", "\n\t", "\r ", "\r\t")):
        return entry.splitlines()

    lines: list[list[str]] = []
    quoted_printable = False
    for line in entry.splitlines():
        if lines and quoted_printable and lines[-1][-1].rstrip().endswith("="):
            lines.append([line])
        elif lines and line.startswith((" ", "\t")):
            lines[-1].append(line[1:])
        else:
            quoted_printable = "QUOTED-PRINTABLE" in line.partition(":")[0].upper()
            lines.append([line])
    return ["".join(parts) for parts in lines]


def get_vcard_value(entry: str, field_name: str) -> list[str]:
    """
    Scans the vCard entry for lines starting with the specific field_name 
    and returns a list of its decoded values, handling parameters like
    ENCODING and CHARSET.
    """
    target_name = field_name.upper()
    cached_line = ""
    charset = "utf-8"
    values = []

    for line in _unfold_lines(entry):
        line = line.strip()
        if cached_line:
            if line.endswith('='):
                cached_line += line[:-1]
                continue  # Wait for the next line to complete the value
            values.append(decode_quoted_printable(cached_line + line, charset))
            cached_line = ""
        else:
            # Skip empty lines or lines that don't start with the target
            # field (after stripping), considering potential grouping prefixes
            if not line or (not line.upper().startswith(target_name) and f".{target_name}" not in line.upper().split(':')[0]):
                continue

            parsed = _parse_vcard_line(line)
            if parsed is None:
                continue

            prop_name, params, raw_value = parsed

            if prop_name != target_name:
                continue

            encoding = params.get('ENCODING')
            charset = params.get('CHARSET', 'utf-8')

            # Apply decoding if ENCODING parameter is present
            if encoding == 'QUOTED-PRINTABLE':
                if raw_value.endswith('='):
                    # Handle soft line breaks in quoted-printable and cache the line
                    cached_line += raw_value[:-1]
                    continue  # Wait for the next line to complete the value
                values.append(decode_quoted_printable(raw_value, charset))
            elif encoding:
                raise NotImplementedError(
                    f"Encoding '{encoding}' not supported yet.")
            else:
                values.append(raw_value)
    return values


def _clean_name(value: str, *, collapse_whitespace: bool = False) -> str:
    """
    Turn a raw vCard name into plain text.

    Unescaped semicolons separate the parts of a structured name and become
    spaces. Backslash escapes (RFC 6350, section 3.4) are resolved.

    Example: 'Acme\\, Inc.;Sales' -> 'Acme, Inc. Sales'
    """
    if "\n" in value:
        value = (
            value.replace("\r\n ", "")
            .replace("\r\n\t", "")
            .replace("\n ", "")
            .replace("\n\t", "")
        )

    if "\\" not in value:
        result = value.replace(";", " ")
    else:
        chunks = value.split("\\\\")
        for i, chunk in enumerate(chunks):
            if ";" in chunk:
                if "\\;" in chunk:
                    chunk = ";".join(p.replace(";", " ") for p in chunk.split("\\;"))
                else:
                    chunk = chunk.replace(";", " ")
            if "\\" in chunk:
                chunk = (
                    chunk.replace("\\,", ",")
                    .replace("\\:", ":")
                    .replace("\\n", " ")
                    .replace("\\N", " ")
                )
            chunks[i] = chunk
        result = "\\".join(chunks)

    return " ".join(result.split()) if collapse_whitespace else result



def process_vcard_entry(entry: str) -> dict | bool:
    """
    Process a vCard entry using pure string manipulation

    Args:
        entry: A string containing a single vCard block.

    Returns:
        A dictionary of the extracted data or False if required fields are missing.
    """

    name = None

    # Extract name in priority: FN -> N -> ORG. A field without a value, such as
    # "FN:" or "N:;;;;", is skipped.
    for field in ("FN", "N", "ORG"):
        name_values = get_vcard_value(entry, field)
        if name_values and (value := _clean_name(name_values[0])).strip():
            name = value
            break

    if not name:
        return False

    numbers = get_vcard_value(entry, "TEL")
    if not numbers:
        return False

    return {
        "full_name": name,
        # Remove duplications, keeping the order of the vCard
        "numbers": list(dict.fromkeys(numbers)),
    }


def read_vcards_file(vcf_file_path, default_country_code: str):
    contacts = []
    with open(vcf_file_path, encoding="utf-8", errors="ignore") as f:
        content = f.read()

    # Split into individual vCards
    vcards = content.split("BEGIN:VCARD")
    for vcard in vcards:
        if "END:VCARD" not in vcard:
            continue

        if contact := process_vcard_entry(vcard):
            contacts.append(contact)

    logging.info(f"Imported {len(contacts)} contacts/vcards")
    return map_number_to_name(contacts, default_country_code)


def filter_chats_by_prefix(chats, prefix: str):
    return {k: v for k, v in chats.items() if k.startswith(prefix)}


def map_number_to_name(contacts, default_country_code: str):
    mapping = []
    for contact in contacts:
        for index, num in enumerate(contact['numbers']):
            normalized = normalize_number(num, default_country_code)
            if len(contact['numbers']) > 1:
                name = f"{contact['full_name']} ({index+1})"
            else:
                name = contact['full_name']
            mapping.append((normalized, name))
    return mapping


def strip_optional_trunk_zero(number: str) -> str:
    """Remove an optional `(0)` or `( 0 )` trunk zero after an international prefix."""
    open_idx = number.find("(")
    while open_idx != -1:
        close_idx = number.find(")", open_idx + 1)
        if close_idx == -1:
            return number

        inner = number[open_idx + 1 : close_idx].strip()
        if inner == "0":
            raw_prefix = number[:open_idx]
            cleaned_prefix = raw_prefix.translate(_CLEAN_TABLE)
            if not cleaned_prefix.isascii():
                cleaned_prefix = "".join(c for c in cleaned_prefix if c in _PREFIX_CHARS)

            if cleaned_prefix in _VALID_TRUNK_PREFIXES:
                return raw_prefix + number[close_idx + 1 :]
            return number

        # Only scan past earlier parens if they hold non-dial text (e.g. "(work)")
        # or wrap the international prefix itself (e.g. "(+44)" or "(0044)").
        cleaned_inner = inner.translate(_CLEAN_TABLE)
        if not cleaned_inner.isascii():
            cleaned_inner = "".join(c for c in cleaned_inner if c in _PREFIX_CHARS)
        if cleaned_inner and not cleaned_inner.startswith(("+", "00")):
            return number

        open_idx = number.find("(", close_idx + 1)

    return number


def normalize_number(number: str, country_code: str):
    # Clean the number
    number = strip_optional_trunk_zero(number).translate(_CLEAN_TABLE)
    if not number.isascii():
        number = "".join(c for c in number if c.isascii() and (c.isdigit() or c == "+"))

    # A number that starts with a + or 00 means it already have a country code
    for starting_char in ('+', "00"):
        if number.startswith(starting_char):
            return number[len(starting_char):]

    # leading zero should be removed
    if number.startswith('0'):
        number = number[1:]
    return country_code + number  # fall back
