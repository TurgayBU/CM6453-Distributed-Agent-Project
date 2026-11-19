// t2: semantic errors are reported, execution continues
begin
  a := 5;
  print a + b;            // b undefined
  c := a / (a - 5);       // division by zero, c stays undefined
  print c;                // c undefined
  d := 1;
  print d / 0 + zz;       // two independent errors
  print a / q;            // only "undefined q", no bogus division error
  print a * 2;            // still works: 10
end
