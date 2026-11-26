"""Embed After Effects word markers in an uncompressed WAV export."""

from collections.abc import Sequence
from pathlib import Path
import struct
from xml.sax.saxutils import escape

from .project import Cue


_RIFF_HEADER = struct.Struct('<4sI4s')
_CHUNK_HEADER = struct.Struct('<4sI')
_MAX_RIFF_SIZE = (1 << 32) - 1
_XMP_ID = b'_PMX'


def _word_marker_packet(words: Sequence[Cue]) -> bytes:
    markers = []
    last_start = -1
    for word in words:
        if type(word.start_ms) is not int or word.start_ms <= last_start:
            raise ValueError('Word markers need distinct, nonnegative start times in timeline order.')
        if not word.text.strip():
            raise ValueError('Each word marker needs text.')
        last_start = word.start_ms
        label = escape(word.text)
        markers.append(f'''<rdf:li rdf:parseType="Resource">
  <xmpDM:startTime>{word.start_ms}</xmpDM:startTime>
  <xmpDM:duration>0</xmpDM:duration>
  <xmpDM:name>{label}</xmpDM:name>
  <xmpDM:comment>{label}</xmpDM:comment>
</rdf:li>''')
    if not markers:
        raise ValueError('Add timed words before exporting audio markers.')

    # Adobe XMP Dynamic Media counts marker positions in the track's timescale.
    marker_xml = '\n'.join(markers)
    return f'''<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>
<x:xmpmeta xmlns:x="adobe:ns:meta/">
  <rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">
    <rdf:Description rdf:about="" xmlns:xmpDM="http://ns.adobe.com/xmp/1.0/DynamicMedia/">
      <xmpDM:Tracks><rdf:Bag><rdf:li rdf:parseType="Resource">
        <xmpDM:trackName>Lyric words</xmpDM:trackName>
        <xmpDM:trackType>Cue</xmpDM:trackType>
        <xmpDM:frameRate>f1000</xmpDM:frameRate>
        <xmpDM:markers><rdf:Seq>
{marker_xml}
        </rdf:Seq></xmpDM:markers>
      </rdf:li></rdf:Bag></xmpDM:Tracks>
    </rdf:Description>
  </rdf:RDF>
</x:xmpmeta>
<?xpacket end="w"?>'''.encode('utf-8')


def write_wav_markers(path: Path, words: Sequence[Cue]) -> None:
    """Append the temporal XMP packet to a newly encoded private RIFF WAV."""
    packet = _word_marker_packet(words)
    pad = b'\0' if len(packet) % 2 else b''
    with path.open('r+b') as stream:
        length = stream.seek(0, 2)
        stream.seek(0)
        header = stream.read(_RIFF_HEADER.size)
        if len(header) != _RIFF_HEADER.size:
            raise ValueError('The encoded audio is an incomplete WAV file.')
        signature, riff_size, format_type = _RIFF_HEADER.unpack(header)
        new_size = length - 8 + _CHUNK_HEADER.size + len(packet) + len(pad)
        if signature == b'RF64' or new_size > _MAX_RIFF_SIZE:
            raise ValueError('Word marker export requires a RIFF WAV smaller than 4 GiB.')
        if signature != b'RIFF' or format_type != b'WAVE' or riff_size != length - 8:
            raise ValueError('The encoded audio is not a complete RIFF WAV file.')

        while stream.tell() < length:
            chunk = stream.read(_CHUNK_HEADER.size)
            if len(chunk) != _CHUNK_HEADER.size:
                raise ValueError('The WAV file has an incomplete chunk header.')
            identifier, size = _CHUNK_HEADER.unpack(chunk)
            next_offset = stream.tell() + size + size % 2
            if next_offset > length:
                raise ValueError('The WAV file has an incomplete chunk.')
            if identifier == _XMP_ID:
                raise ValueError('The encoded WAV already contains XMP metadata.')
            stream.seek(next_offset)

        stream.write(_CHUNK_HEADER.pack(_XMP_ID, len(packet)))
        stream.write(packet)
        stream.write(pad)
        stream.seek(4)
        stream.write(struct.pack('<I', new_size))
