# Timing noise in millisecond pulsar arrays

## Abstract

Pulsar timing arrays measure nanosecond arrival-time residuals from millisecond pulsars. We characterize red noise and interstellar dispersion variations across a fifteen-year dataset and show that a Gaussian-process model reduces residual scatter without absorbing a low-frequency gravitational-wave background.

## 1. Setting

Pulsar timing arrays time a set of millisecond pulsars to within nanoseconds. Any signal that is
common to all pulsars, such as a gravitational-wave background, must be separated from noise that
belongs to individual pulsars or to the interstellar medium.

## 2. Noise components

We model three components: white measurement noise, achromatic red noise intrinsic to each
pulsar, and chromatic dispersion-measure variations caused by the changing column of ionized gas
between the pulsar and Earth. Each red and dispersion component is described as a stationary
Gaussian process with a power-law spectrum.

## 3. Dataset and inference

We analyse fifteen years of arrival times from forty-five pulsars observed at two radio
frequencies. Hyperparameters are sampled with nested sampling, and the dispersion component is
tied to the observing frequency through a fixed chromatic index.

## 4. Results

The Gaussian-process dispersion model reduces the residual scatter by about thirty percent
compared with piecewise-constant dispersion corrections, and it does so without absorbing power
at the lowest frequencies where a gravitational-wave background would appear. Injection tests
confirm that a simulated background is recovered with negligible bias.
