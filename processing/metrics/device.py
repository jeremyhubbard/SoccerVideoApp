"""Which processor to use for finding people: the graphics card if PyTorch can use it."""

import torch


def best():
    """(device, bits per number). AMD's version of PyTorch also calls its cards "cuda"."""
    if torch.cuda.is_available():
        return "cuda:0", 16
    if torch.backends.mps.is_available():  # Mac
        return "mps", 32
    return "cpu", 32


if __name__ == "__main__":
    device, _ = best()
    print(torch.cuda.get_device_name(0) if device.startswith("cuda") else device)
