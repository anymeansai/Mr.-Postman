"""The few signal tools that beats.py and render.py took from scipy, in numpy alone."""
import numpy as np


def hann(n):
    return .5 - .5 * np.cos(2 * np.pi * np.arange(n) / n)


def rfft(x):
    """In numpy 2 a float32 comes back as complex64, as in scipy."""
    return np.fft.rfft(x, axis=1)


def _edge(x, before, after):
    return np.concatenate([np.full(before, x[0]), x, np.full(after, x[-1])])


def uniform_filter1d(x, size):
    """scipy.ndimage.uniform_filter1d(x, size, mode="nearest") for one row of numbers."""
    x = np.asarray(x, np.float64)
    total = np.concatenate([[0.], np.cumsum(_edge(x, size // 2, size - 1 - size // 2))])
    return (total[size:] - total[:-size]) / size


def percentile_filter(x, percent, size, block=20000):
    """scipy.ndimage.percentile_filter(x, percent, size, mode="nearest"): the value itself, nothing in between."""
    windows = np.lib.stride_tricks.sliding_window_view(_edge(x, size // 2, size - 1 - size // 2), size)
    rank = min(int(size * percent / 100.), size - 1)
    return np.concatenate([np.partition(windows[i:i + block], rank, axis=1)[:, rank] for i in range(0, len(windows), block)])


def zoom_fft(x, lo, hi, n, fs):
    """scipy.signal.zoom_fft(x, [lo, hi], n, fs=fs, endpoint=True): Bluestein's chirp z-transform, n points from lo to hi Hz."""
    m = len(x)
    k = np.arange(max(m, n), dtype=np.float64)
    step = (hi - lo) / (n - 1) / fs
    chirp = np.exp(-1j * np.pi * np.remainder(k * k * step, 2))
    turn = np.exp(-2j * np.pi * np.remainder(lo / fs * np.arange(m), 1))
    size = 1 << (m + n - 2).bit_length()
    back = np.zeros(size, complex)
    back[:n] = chirp[:n].conj()
    back[size - m + 1:] = chirp[1:m][::-1].conj()
    return np.fft.ifft(np.fft.fft(x * turn * chirp[:m], size) * np.fft.fft(back))[:n] * chirp[:n]


def highpass(x, order, hz, fs, block=1 << 18, lap=8192):
    """scipy.signal.sosfiltfilt(butter(order, hz, "hp"), x), so forwards and backwards: no phase shift, |H|^2. Its loop over
    all samples would take minutes here. The same |H|^2 on the spectrum of one piece after the other does not, and a long
    song needs no more memory than a short one. lap: what a piece hears of its neighbours, far longer than the filter rings."""
    pad = min(3 * (2 * (order // 2) + 1), len(x) - 1)
    before, after = 2 * x[0] - x[pad:0:-1], 2 * x[-1] - x[-2:-pad - 2:-1]  # the song turned over at both ends, as scipy does it
    y = np.concatenate([np.full(lap, before[0]), before, x, after, np.full(lap, after[-1])])
    n = 1 << (min(block, len(x)) + 3 * lap).bit_length()
    with np.errstate(divide="ignore"):
        gain = 1 / (1 + (np.tan(np.pi * hz / fs) / np.tan(np.pi * np.arange(n // 2 + 1) / n)) ** (2 * order))
    out = np.empty(len(x))
    for i in range(0, len(x), block):
        piece = y[i + pad:i + pad + block + 2 * lap].astype(np.float64)
        done = np.fft.irfft(np.fft.rfft(piece, n) * gain, n)[lap:lap + block]
        out[i:i + block] = done[:len(x) - i]
    return out


def upsample4(x):
    """scipy.signal.resample_poly(x, 4, 1, axis=0): Kaiser(5) windowed sinc, 81 taps."""
    half = 40
    t = np.arange(-half, half + 1)
    h = np.sinc(t / 4) * np.kaiser(2 * half + 1, 5.0)
    h = 4 * h / h.sum()
    x = np.asarray(x, np.float32)
    out = np.empty((len(x) * 4, *x.shape[1:]), np.float32)
    padded = np.pad(x, [(10, 10)] + [(0, 0)] * (x.ndim - 1))
    for phase in range(4):  # sample n*4+phase takes h[half+phase+4j] * x[n-j], j = -10..10
        total = 0
        for j in range(-10, 11):
            at = half + phase + 4 * j
            if 0 <= at <= 2 * half:
                total = total + np.float32(h[at]) * padded[10 - j:10 - j + len(x)]
        out[phase::4] = total
    return out
