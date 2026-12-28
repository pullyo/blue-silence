use std::io::{self, BufRead, Write};
use std::process::ExitCode;

const MAX_FRAME: usize = 2048;
const MAX_REQUESTS: usize = 512;
const MAX_TASKS: usize = 64;
const MAX_DEPS: usize = 8;
const MAX_RUNNING: usize = 8;

#[derive(Clone, Copy, PartialEq)]
enum State {
    Ready(u8),
    Running(u8),
    Succeeded,
    Failed,
    Blocked,
}

struct Scheduler {
    cap: usize,
    deps: Vec<Vec<usize>>,
    states: Vec<State>,
}

fn number(field: &str) -> Result<usize, ()> {
    if field.is_empty()
        || (field.len() > 1 && field.starts_with('0'))
        || !field.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err(());
    }
    field.parse().map_err(|_| ())
}

impl Scheduler {
    fn new(cap: &str, rows: &[&str]) -> Result<Self, ()> {
        let cap = number(cap)?;
        if !(1..=MAX_RUNNING).contains(&cap) || !(1..=MAX_TASKS).contains(&rows.len()) {
            return Err(());
        }
        let mut deps = Vec::with_capacity(rows.len());
        for row in rows {
            let mut indexes = Vec::new();
            if *row != "-" {
                for field in row.split(',') {
                    let index = number(field)?;
                    if index >= rows.len()
                        || indexes.len() == MAX_DEPS
                        || indexes.last().is_some_and(|previous| *previous >= index)
                    {
                        return Err(());
                    }
                    indexes.push(index);
                }
            }
            deps.push(indexes);
        }

        // Remove vertices whose predecessors have already been visited.
        let mut visited = vec![false; deps.len()];
        for _ in 0..deps.len() {
            let vertex = deps
                .iter()
                .enumerate()
                .position(|(index, edges)| !visited[index] && edges.iter().all(|&p| visited[p]))
                .ok_or(())?;
            visited[vertex] = true;
        }
        Ok(Self {
            cap,
            deps,
            states: vec![State::Ready(1); rows.len()],
        })
    }

    fn complete(&mut self, ticket: &str, outcome: &str) -> Result<(), ()> {
        let (index, attempt) = ticket.split_once(':').ok_or(())?;
        let attempt = u8::try_from(number(attempt)?).map_err(|_| ())?;
        let state = self.states.get_mut(number(index)?).ok_or(())?;
        if *state != State::Running(attempt) {
            return Err(());
        }
        *state = match outcome {
            "S" => State::Succeeded,
            "F" => State::Failed,
            "R" if attempt == 1 => State::Ready(2),
            "R" => State::Failed,
            _ => return Err(()),
        };
        Ok(())
    }

    fn next(&mut self) -> String {
        loop {
            let blocked = self.states.iter().enumerate().position(|(index, state)| {
                matches!(state, State::Ready(_))
                    && self.deps[index]
                        .iter()
                        .any(|&p| matches!(self.states[p], State::Failed | State::Blocked))
            });
            match blocked {
                Some(index) => self.states[index] = State::Blocked,
                None => break,
            }
        }

        let running = self
            .states
            .iter()
            .filter(|state| matches!(state, State::Running(_)))
            .count();
        let mut room = self.cap - running;
        let mut tickets = Vec::new();
        for index in 0..self.states.len() {
            if room == 0 {
                break;
            }
            if let State::Ready(attempt) = self.states[index] {
                if self.deps[index]
                    .iter()
                    .all(|&p| self.states[p] == State::Succeeded)
                {
                    self.states[index] = State::Running(attempt);
                    tickets.push(format!("{index}:{attempt}"));
                    room -= 1;
                }
            }
        }
        if !tickets.is_empty() {
            return format!("V1 RUN {}", tickets.join(" "));
        }
        if running > 0 {
            return "V1 WAIT".into();
        }
        let terminal: Vec<_> = self
            .states
            .iter()
            .map(|state| match state {
                State::Succeeded => "S",
                State::Failed => "F",
                State::Blocked => "B",
                _ => unreachable!("a validated DAG has no remaining eligible tasks"),
            })
            .collect();
        format!("V1 END {}", terminal.join(" "))
    }
}

fn read_frame(input: &mut impl BufRead, frame: &mut Vec<u8>) -> Result<(), ()> {
    frame.clear();
    loop {
        let chunk = input.fill_buf().map_err(|_| ())?;
        let newline = chunk.iter().position(|&byte| byte == b'\n');
        let length = newline.map_or(chunk.len(), |index| index + 1);
        if length == 0 || frame.len() + length > MAX_FRAME {
            return Err(());
        }
        frame.extend_from_slice(&chunk[..length]);
        input.consume(length);
        if newline.is_some() {
            return Ok(());
        }
        if frame.len() == MAX_FRAME {
            return Err(());
        }
    }
}

fn reply(output: &mut impl Write, line: &str) -> Result<(), ()> {
    writeln!(output, "{line}").map_err(|_| ())?;
    output.flush().map_err(|_| ())
}

fn serve(input: &mut impl BufRead, output: &mut impl Write) -> Result<(), ()> {
    let mut frame = Vec::with_capacity(MAX_FRAME);
    let mut scheduler = None;
    for request in 1..=MAX_REQUESTS {
        read_frame(input, &mut frame)?;
        let content = &frame[..frame.len() - 1];
        if !content.iter().all(|byte| (b' '..=b'~').contains(byte)) {
            return Err(());
        }
        let line = std::str::from_utf8(content).map_err(|_| ())?;
        if request == MAX_REQUESTS && line != "V1 STOP" {
            return Err(());
        }
        let fields: Vec<_> = line.split(' ').collect();
        match (&mut scheduler, fields.as_slice()) {
            (None, ["V1", "INIT", cap, rows @ ..]) => {
                scheduler = Some(Scheduler::new(cap, rows)?);
                reply(output, "V1 OK")?;
            }
            (Some(scheduler), ["V1", "NEXT"]) => reply(output, &scheduler.next())?,
            (Some(scheduler), ["V1", "DONE", ticket, outcome]) => {
                scheduler.complete(ticket, outcome)?;
                reply(output, "V1 OK")?;
            }
            (Some(_), ["V1", "STOP"]) => return reply(output, "V1 BYE"),
            _ => return Err(()),
        }
    }
    Err(())
}

fn main() -> ExitCode {
    let mut output = io::stdout().lock();
    if serve(&mut io::stdin().lock(), &mut output).is_ok() {
        ExitCode::SUCCESS
    } else {
        let _ = reply(&mut output, "V1 ERROR");
        ExitCode::from(2)
    }
}
