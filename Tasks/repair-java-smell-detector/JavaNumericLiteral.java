package Designite.smells.implementationSmells;

import java.math.BigInteger;
import java.util.Locale;

/** Java source tokens, not decimal strings; unary signs are separate AST nodes. */
public final class JavaNumericLiteral {
    private JavaNumericLiteral() {}

    public static boolean isZeroOrOne(String token) {
        String value = token.toLowerCase(Locale.ROOT).replace("_", "");
        boolean hex = value.startsWith("0x");
        boolean binary = value.startsWith("0b");
        boolean floating = hex ? value.contains("p")
                : !binary && (value.contains(".") || value.contains("e")
                    || value.endsWith("f") || value.endsWith("d"));
        if (floating) {
            double number = value.endsWith("f")
                    ? Float.parseFloat(value) : Double.parseDouble(value);
            return number == 0.0 || number == 1.0;
        }
        if (value.endsWith("l")) {
            value = value.substring(0, value.length() - 1);
        }
        int radix = hex ? 16 : binary ? 2 : value.startsWith("0") ? 8 : 10;
        if (hex || binary) {
            value = value.substring(2);
        }
        BigInteger number = new BigInteger(value, radix);
        return number.equals(BigInteger.ZERO) || number.equals(BigInteger.ONE);
    }
}
