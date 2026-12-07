"""What a destination actually does with a generated table.

The worst defect in the real compliance-matrix rebuild was silent: half a
9,700-row appendix missing from the delivered PDF, with no warning anywhere in
the build log. The cause was an assumption — that a file with a .csv extension
is read as RFC 4180. The typesetting layer reads brace-delimited fields instead,
so a field quoted the standard way (``"a, b"``) dropped its **entire row**.

So a target's quoting contract is declared here, as a profile with both a writer
and a reader, and the pair is checked by a round-trip property test over
adversarial values. A value the target cannot carry is rejected at export time,
loudly, rather than emitted for the destination to drop quietly.
"""
import csv
import io
from dataclasses import dataclass


class UnrepresentableValue(ValueError):
    """A value this destination cannot carry, named rather than mangled."""


@dataclass(frozen=True)
class RendererProfile:
    name: str
    separator: str
    describe: str

    # ── writer ──────────────────────────────────────────────────────────────
    def unrepresentable(self, value: str) -> str:
        """Why this destination cannot carry the value, "" when it can."""
        raise NotImplementedError

    def render_field(self, value: str) -> str:
        raise NotImplementedError

    def read_rows(self, text: str) -> list:
        raise NotImplementedError

    def render_rows(self, rows) -> str:
        out = []
        for row in rows:
            fields = []
            for value in row:
                reason = self.unrepresentable(value)
                if reason:
                    raise UnrepresentableValue(f"{self.name}: {reason} — {value!r}")
                fields.append(self.render_field(value))
            out.append(self.separator.join(fields))
        return "\n".join(out) + "\n"


class Rfc4180Profile(RendererProfile):
    """The convention most tools mean by "CSV": quotes doubled inside quotes."""

    def unrepresentable(self, value: str) -> str:
        return ""  # RFC 4180 can carry anything, newlines included

    def render_field(self, value: str) -> str:
        if any(ch in value for ch in (self.separator, '"', "\n", "\r")):
            return '"' + value.replace('"', '""') + '"'
        return value

    def read_rows(self, text: str) -> list:
        return [
            row
            for row in csv.reader(io.StringIO(text), delimiter=self.separator)
            if row != []
        ]


class BraceProfile(RendererProfile):
    """csvsimple's convention, as the UVIE/ICD LaTeX toolchain reads it.

    A field carrying the separator is wrapped in braces; standard double quotes
    are *not* a grouping character here, which is the whole trap — quote a field
    the RFC 4180 way and the row disappears without a message.

    Two things it cannot carry, both rejected rather than mangled: a newline
    (the row ends there) and unbalanced braces (the grouping never closes, and
    everything after it is swallowed).
    """

    def unrepresentable(self, value: str) -> str:
        if "\n" in value or "\r" in value:
            return "a line break ends the row"
        depth = 0
        for char in value:
            depth += (char == "{") - (char == "}")
            if depth < 0:
                return "unbalanced braces"
        return "unbalanced braces" if depth else ""

    def render_field(self, value: str) -> str:
        needs_group = (
            self.separator in value
            or value != value.strip()
            or value.startswith("{")
            or "{" in value
            or "}" in value
        )
        return "{" + value + "}" if needs_group else value

    def read_rows(self, text: str) -> list:
        return [self._read_row(line) for line in text.splitlines() if line != ""]

    def _read_row(self, line: str) -> list:
        fields, field, depth, grouped = [], [], 0, False
        for char in line:
            if char == "{":
                depth += 1
                if depth == 1 and not field:
                    grouped = True  # opening brace of a grouped field: not content
                    continue
            elif char == "}":
                depth -= 1
                if depth == 0 and grouped:
                    continue  # its closing brace
            elif char == self.separator and depth == 0:
                fields.append("".join(field))
                field, grouped = [], False
                continue
            field.append(char)
        fields.append("".join(field))
        return fields


# The DOORS-compatible export RM itself reads back.
RFC4180 = Rfc4180Profile(
    name="rfc4180",
    separator=";",
    describe="RFC 4180 quoting, semicolon separated — RM/DOORS round trip",
)

# The LaTeX pipeline this report is typeset by. Confirmed against the toolchain,
# not assumed from the file extension.
CSVSIMPLE = BraceProfile(
    name="csvsimple",
    separator=";",
    describe="brace-grouped fields, semicolon separated — LaTeX csvsimple",
)

PROFILES = {profile.name: profile for profile in (RFC4180, CSVSIMPLE)}
