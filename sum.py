def square(n: int) -> int:
    r = n * n;
    return r

s = 0
for i in range(1, 11):
    d = square(i)
    s += d
    print(f"{d}까지 합은 {s}")
