const pad2 = (n: number) => String(n).padStart(2, "0");

export const fmtClock = (at: number) => {
    const d = new Date(at * 1000);
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
};

export const fmtElapsed = (sec: number) => {
    const s = Math.max(0, Math.floor(sec));
    const m = Math.floor(s / 60);
    const h = Math.floor(m / 60);
    return h > 0
        ? `${h}:${pad2(m % 60)}:${pad2(s % 60)}`
        : `${m}:${pad2(s % 60)}`;
};
