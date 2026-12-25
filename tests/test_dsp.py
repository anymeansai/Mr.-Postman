"""dsp.py replaces scipy, so that the program can run on a phone. It has to give the same numbers."""
import numpy as np
import pytest
import scipy.ndimage
import scipy.signal

from postman import dsp

RATE = 44100
NOISE = (np.random.default_rng(1).standard_normal(RATE * 13) * .2).astype(np.float32)
CURVE = np.random.default_rng(2).random(7001)


def near(mine, theirs, much):
    assert mine.shape == theirs.shape and mine.dtype == theirs.dtype
    assert np.abs(mine - theirs).max() < much


def test_window_and_spectrum():
    near(dsp.hann(1024), scipy.signal.get_window("hann", 1024), 1e-15)
    pieces = NOISE[:1024 * 20].reshape(20, 1024)
    near(dsp.rfft(pieces), scipy.fft.rfft(pieces, axis=1), 1e-4)


@pytest.mark.parametrize("size", [3, 5, 50, 51, 60])
def test_running_mean_and_quarter(size):
    near(dsp.uniform_filter1d(CURVE, size), scipy.ndimage.uniform_filter1d(CURVE, size, mode="nearest"), 1e-11)
    near(dsp.percentile_filter(CURVE, 25, size, block=999), scipy.ndimage.percentile_filter(CURVE, 25, size, mode="nearest"), 1e-15)


@pytest.mark.parametrize("n, lo, hi", [(13001, 70 / 60 * 2, 200 / 60 * 2), (61, 2.8, 2.81)])
def test_a_close_look_at_a_few_tempos(n, lo, hi):
    near(dsp.zoom_fft(CURVE - .5, lo, hi, n, 172.265625), scipy.signal.zoom_fft(CURVE - .5, [lo, hi], n, fs=172.265625, endpoint=True), 1e-8)


@pytest.mark.parametrize("length, block", [(len(NOISE), 1 << 18), (len(NOISE), 40_000), (3000, 1 << 18), (len(NOISE), 1 << 20)])
def test_without_the_bass(length, block):
    song = NOISE[:length]
    theirs = scipy.signal.sosfiltfilt(scipy.signal.butter(4, 1000, "hp", fs=RATE, output="sos"), song)
    mine = dsp.highpass(song, 4, 1000, RATE, block)
    near(mine[:-400], theirs[:-400], 1e-8)
    assert np.abs(mine - theirs).max() < .1  # the last few milliseconds: scipy guesses there what would come after the song


def test_the_loudest_point_between_the_samples():
    sound = NOISE[:RATE * 4].reshape(-1, 2)
    near(dsp.upsample4(sound), scipy.signal.resample_poly(sound, 4, 1, axis=0), 1e-6)
