CXX      = g++
CXXFLAGS = -std=c++17 -Wall -Wextra

calc: calc.cpp scanner.cpp tokens.h
	$(CXX) $(CXXFLAGS) -o calc calc.cpp scanner.cpp

test: calc
	./run_tests.sh

clean:
	rm -f calc
