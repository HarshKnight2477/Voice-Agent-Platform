/** "Dr Meera Rao" is greeted as "Dr Meera", not as "Dr". */
export function callName(fullName: string): string {
  const [first = "", second = ""] = fullName.trim().split(/\s+/);
  return /^(dr|doctor|mr|mrs|ms|miss|prof|shri|smt)\.?$/i.test(first) && second ? `${first} ${second}` : first;
}
