"""Detect a narrow, nonproductive punctuation loop without executing output."""


def repeated_closing_tail(text):
    if len(text) < 4096:
        return False
    tail = text[-2048:]
    if any(character not in '}],"\\ \t\r\n' for character in tail):
        return False
    return any(tail == (tail[:width] * (len(tail) // width + 1))[:len(tail)]
               for width in range(1, 33))
